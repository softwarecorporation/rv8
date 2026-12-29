"""Compare CharacterData.substringData in two RV8 builds and Chromium."""

import argparse
import filecmp
import itertools
import json
import math
import os
import signal
import sys

from playwright.sync_api import sync_playwright

from compare_callbacks import session, stats, timeout


CHECK = r'''(fixtures => {
    const result = [];
    for (const [s, ranges] of fixtures) {
        const t = document.createTextNode(s);
        for (const [i,n] of ranges) {
            try {
                const v = t.substringData(i,n);
                result.push(Array.from({length:v.length}, (_,k)=>v.charCodeAt(k)));
            } catch(e) { result.push(e.name); }
        }
        if (t.data !== s || t.length !== s.length) throw Error('modified source');
    }
    return JSON.stringify(result);
})'''
BENCH = r'''(([kind, reps, pos, n]) => {
    let s = (kind === 'ascii' ? 'abcd' : 'A🚀中').repeat(reps);
    if (kind === 'lone') s = s.slice(0,-1)+'\ud800';
    const t = document.createTextNode(s), i = pos < 0 ? s.length+pos : pos;
    const want = s.slice(i,i+n);
    function run(k) {
        let sum=0, v;
        const start=performance.now();
        for (let j=0; j<k; j++) {
            v=t.substringData(i,n);
            sum+=v.length+(v.charCodeAt(0)|0)+(v.charCodeAt(v.length-1)|0);
        }
        const ms=performance.now()-start;
        const expected = want.length + (want.charCodeAt(0)|0) + (want.charCodeAt(want.length-1)|0);
        if (v!==want || sum!==k*expected || t.data!==s) throw Error('bad read');
        return ms;
    }
    run(256);
    return run(4096);
})'''
# Source, repetitions, UTF-16 offset (negative from end), count.
CASES = {
    'shortLow': ('mixed', 2, -2, 1), 'headLow': ('mixed', 1024, 2, 1),
    'midLow': ('mixed', 1024, 2050, 1), 'tailLow': ('mixed', 1024, -2, 1),
    'tailHigh': ('mixed', 1024, -3, 1), 'tailPair': ('mixed', 1024, -3, 2),
    'across': ('mixed', 1024, -6, 4), 'tailZero': ('mixed', 1024, -2, 0),
    'ascii': ('ascii', 1024, -2, 1), 'lone': ('lone', 1024, -2, 1),
}
TAIL = ('tailLow', 'tailHigh', 'tailPair', 'across', 'tailZero')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    args = parser.parse_args()
    if filecmp.cmp(args.baseline, args.candidate, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.baseline, 'B': args.candidate}
    fixtures, expected = [], []
    for s in ('', 'A🚀中🚀B', '🚀🚀', '\ud800🚀\udc00', 'abc', 'A🚀中'*1024,
              'A🚀中'*1023+'A🚀\ud800', 'a'*4092+'A🚀中', 'A🚀中'+'a'*4092):
        raw = s.encode('utf-16le', 'surrogatepass')
        units = [a + 256*b for a, b in zip(raw[::2], raw[1::2])]
        size = len(units)
        offsets = (range(size+2) if size < 20 else
                   [0, 1, 2, 3, *range(2045, 2051), *range(size-8, size+2)])
        ranges = list(itertools.product([*offsets, 2**32-1], [0, 1, 2, 3, 4, 7, 2**32-1]))
        fixtures.append([s, ranges])
        expected.extend(units[i:i+n] if i <= size else 'IndexSizeError' for i, n in ranges)
    check = f'{CHECK}({json.dumps(fixtures)})'
    scripts = {k: f'{BENCH}({json.dumps(v)})' for k, v in CASES.items()}
    keys = list(CASES)
    pairs = []
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i, order in enumerate(list(itertools.permutations('ABC')) * 2):
            shift = i % len(keys)
            pair = {}
            for side in order:
                signal.alarm(90)
                try:
                    with session(driver, side, binaries) as (evaluate, version, get_pid):
                        pid = get_pid()
                        if json.loads(evaluate(check)) != expected:
                            raise ValueError(f'{side}: incorrect UTF-16 result or exception')
                        ms = {k: float(evaluate(scripts[k])) for k in keys[shift:] + keys[:shift]}
                        if not all(math.isfinite(v) and v > 0 for v in ms.values()):
                            raise ValueError(f'{side}: invalid times {ms}')
                finally:
                    signal.alarm(0)
                print(json.dumps(dict(round=i, order=''.join(order), side=side, version=version,
                                      pid=pid, checks=len(expected), load=os.getloadavg()[0], ms=ms)), flush=True)
                pair[side] = dict(ms, fiveTail=sum(ms[k] for k in TAIL))
            pairs.append(pair)
    print('case', args.baseline, args.candidate, 'Chromium', 'B-A ms', 'paired %', 'B faster',
          sep='\t', file=sys.stderr)
    for key in (*keys, 'fiveTail'):
        a, b, c = [[p[side][key] for p in pairs] for side in 'ABC']
        delta = [y-x for x, y in zip(a, b)]
        pct = [100*(y/x-1) for x, y in zip(a, b)]
        print(key, stats(a), stats(b), stats(c), stats(delta), stats(pct), sum(d < 0 for d in delta),
              sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
