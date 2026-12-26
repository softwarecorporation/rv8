"""Compare short DOM string reads in two RV8 builds or one build and Chromium."""

import argparse
import filecmp
import json
import math
import os
import signal
import sys
from contextlib import nullcontext
from statistics import median

from playwright.sync_api import sync_playwright

from compare_callbacks import session, stats, timeout


WARM, TIMED = 8192, 131072
GETTERS = {'element': 'root.textContent', 'data': 't.data'}
SCRIPT = r'''((s, warm, timed) => {
    const root = document.createElement('div'), t = root.appendChild(document.createTextNode(s));
    const list = root.childNodes;
    function check(value) {
        if (root.childNodes !== list || list.length !== 1 || list[0] !== t ||
            t.parentNode !== root || t.data !== value || t.nodeValue !== value ||
            root.textContent !== value || EXPR !== value) throw Error('wrong identity or value');
    }
    function read(n) {
        let sum = 0, last;
        const len = s.length, start = performance.now();
        for (let i=0; i<n; i++) {
            last = EXPR;
            sum += last.length + last.charCodeAt(i % len);
        }
        const elapsed = performance.now()-start;
        if (last !== s) throw Error('stale return');
        check(s);
        return [elapsed, sum, Array.from({length:len}, (_,i) => last.charCodeAt(i))];
    }
    check(s);
    const first = read(warm), second = read(timed), held = EXPR;
    const edit = '\udfff\x00é🚀\ud800';
    t.replaceData(1, 3, edit);
    check(s.slice(0,1) + edit + s.slice(4));
    if (held !== s) throw Error('retained string changed');
    t.data = s;
    check(s);
    t.nodeValue = 'changed\0中';
    check('changed\0中');
    return JSON.stringify([first,second]);
})'''


def cases(sweep):
    texts = {'mixed': 'Zé中🚀Aβ!' * 4, 'ascii': 'first-0123456789second-ABCDEFGHI',
             'latin1': 'ZéÿAßøÀ!' * 4, 'utf16': 'Z\ud800A\udfff中éB!' * 4}
    sizes = (15, 16, 64, 65)
    for n in sizes:
        block = 'Zé中🚀Aβ!'
        prefix = block * (n // len(block.encode()))
        texts[f'mixed-{n}B'] = prefix + 'x' * (n - len(prefix.encode()))
    if sweep:
        for n in sizes:
            texts[f'ascii-{n}B'] = 'Z' + 'a' * (n - 2) + '!'
            texts[f'latin1-{n}B'] = 'éÿ' * (n // 4) + 'é' * (n % 4 // 2) + 'x' * (n % 2)
    for label, text in texts.items():
        if '-' in label and label.split('-')[1] != f'{len(text.encode())}B':
            raise ValueError(f'wrong UTF-8 size for {label}')
    return texts


def measure(evaluate, getter, text):
    script = SCRIPT.replace('EXPR', GETTERS[getter])
    samples = json.loads(evaluate(f'{script}({json.dumps(text)},{WARM},{TIMED})'))
    raw = text.encode('utf-16le', 'surrogatepass')
    units = [a + 256*b for a, b in zip(raw[::2], raw[1::2])]
    for (ms, total, got), n in zip(samples, (WARM, TIMED), strict=True):
        cycles, tail = divmod(n, len(units))
        expected = n * len(units) + cycles * sum(units) + sum(units[:tail])
        if (got != units or total != expected or type(ms) not in (int, float) or
                not math.isfinite(ms) or ms < 0 or (n == TIMED and not ms)):
            raise ValueError(f'{getter} {text!r}: invalid sample {samples}')
    return samples[1][0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate', help='second renderer or chromium')
    parser.add_argument('--sweep', action='store_true', help='also test ASCII and Latin-1 byte boundaries')
    args = parser.parse_args()
    reference = args.candidate == 'chromium'
    if not reference and filecmp.cmp(args.baseline, args.candidate, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.baseline, 'B': args.candidate}
    texts = cases(args.sweep)
    labels = list(texts)
    pairs = []
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() if reference else nullcontext() as driver:
        for i in range(len(labels)):
            order = ('AB', 'BA', 'BA', 'AB')[i % 4]
            shift = (i * (5 if args.sweep else 1)) % len(labels)
            getters = list(GETTERS)[::1 if i % 2 == 0 else -1]
            pair = {}
            for side in order:
                engine = 'C' if reference and side == 'B' else side
                signal.alarm(90)
                try:
                    with session(driver, engine, binaries) as (evaluate, version, _):
                        ms = {f'{g}/{k}': measure(evaluate, g, texts[k])
                              for k in labels[shift:] + labels[:shift] for g in getters}
                finally:
                    signal.alarm(0)
                print(json.dumps(dict(round=i, order=order, side=side, version=version,
                                      load=os.getloadavg()[0], ms=ms), allow_nan=False), flush=True)
                pair[side] = dict(ms, total=sum(ms.values()))
            pairs.append(pair)
    print('case', args.baseline, args.candidate, 'B-A ms', 'B faster', 'paired %', sep='\t', file=sys.stderr)
    for key in pairs[0]['A']:
        a, b = [[p[side][key] for p in pairs] for side in 'AB']
        delta = [y-x for x, y in zip(a, b)]
        pct = median(100*d/x for d, x in zip(delta, a))
        print(key, stats(a), stats(b), stats(delta), sum(d < 0 for d in delta),
              f'{pct:.2f}', sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
