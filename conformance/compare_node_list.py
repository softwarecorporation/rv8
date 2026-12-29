"""Compare static NodeList presence, reads and searches in two RV8 builds and Chromium."""

import argparse
import hashlib
import itertools
import json
import math
import signal
import sys
import time
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare_callbacks import session, stats, timeout


CASES = ['hit', 'miss', 'read', 'readMiss', 'combined', 'length', 'array', 'indexOf', 'manual']
SETUP = r'''(() => {
    const root = document.createElement('div');
    const nodes = Array.from({length: 64}, () => document.createElement('span'));
    for (const node of nodes) root.append(node);
    const list = root.querySelectorAll('span'), live = root.childNodes;
    const probe = root.querySelectorAll('span'), receiver = {};
    const length = Object.getOwnPropertyDescriptor(NodeList.prototype, 'length').get;
    let rejected = false;
    try { length.call(Object.create(NodeList.prototype)); } catch (e) { rejected = e instanceof TypeError; }
    Object.setPrototypeOf(probe, {get length() { return 1; }, get 64() { return this; }});
    if (!rejected || probe.length !== 1 || length.call(probe) !== 64 ||
        Reflect.get(probe, 64, receiver) !== receiver || Reflect.get(probe, 1, receiver) !== nodes[1] ||
        !(64 in probe) || Object.hasOwn(probe, 64) || Reflect.deleteProperty(probe, '1') ||
        !Reflect.deleteProperty(probe, '64') || Object.getOwnPropertyDescriptor(probe, '1').writable ||
        Array.prototype.indexOf.call(probe, nodes[1]) !== -1) throw Error('receiver or prototype');
    nodes[0].remove();
    if (live[0] !== nodes[1] || list[0] !== nodes[0] || 63 in live) throw Error('live removal');
    root.insertBefore(nodes[0], nodes[1]);
    if (live[0] !== nodes[0] || !(63 in live)) throw Error('live restoration');
    for (let i = 0; i < 64; i++) {
        if (!(i in list) || i + 64 in list || list[i] !== nodes[i] || list[i + 64] !== undefined)
            throw Error('index ' + i);
    }
    const cases = {
        hit: 'j in list', miss: '(j + 64) in list',
        read: 'list[j] === nodes[j]', readMiss: 'list[j + 64] === undefined',
        combined: 'j in list && list[j] === nodes[j]', length: 'list.length === 64',
        array: 'nodes[j] === copy[j]', indexOf: 'Array.prototype.indexOf.call(list, nodes[31]) === 31',
        manual: '(() => { for (let k = 0; k < 32; k++) if (list[k] === nodes[31]) return k === 31; return false; })()'
    };
    const copy = nodes.slice();
    window.batch = {};
    for (const [name, expression] of Object.entries(cases)) {
        // Keep dispatch outside the timed loop and warm the same function we measure.
        const run = new Function('list', 'nodes', 'copy', 'n', `
            let sum = 0;
            const start = performance.now();
            for (let i = 0; i < n; i++) {
                const j = (i * 17 + 3) & 63;
                sum += (${expression}) ? j + 1 : -(j + 1);
            }
            return JSON.stringify([performance.now() - start, sum]);`);
        batch[name] = n => run(list, nodes, copy, n);
    }
    return JSON.stringify(Object.keys(batch));
})()'''


def sample(evaluate, cases):
    if json.loads(evaluate(SETUP)) != CASES:
        raise ValueError('incomplete NodeList setup')
    rows = {}
    for case in cases:
        count = 32768 if case in ('manual', 'indexOf') else 1048576
        for n in (count // 8, count):
            start = time.perf_counter()
            ms, checksum = json.loads(evaluate(f'batch.{case}({n})'))
            host = (time.perf_counter() - start) * 1000
            # Each block visits every index once. Only the presence miss must return false.
            expected = n // 64 * sum(range(1, 65)) * (-1 if case == 'miss' else 1)
            if checksum != expected or not 0 <= ms < math.inf or (n == count and ms == 0):
                raise ValueError((case, n, ms, checksum))
        rows[case] = dict(ms=ms, host=host, checksum=checksum, iterations=n)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    parser.add_argument('--smoke', action='store_true', help='one checked round without comparison')
    args = parser.parse_args()
    binaries = {'A': args.baseline, 'B': args.candidate}
    hashes = {k: hashlib.sha256(Path(v).read_bytes()).hexdigest() for k, v in binaries.items()}
    if hashes['A'] == hashes['B']:
        parser.error('choose different renderer builds')
    print(hashes, file=sys.stderr)
    orders = list(itertools.permutations('ABC')) * 2
    pairs = []
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i, order in enumerate(orders):
            k = i % len(CASES)
            cases = CASES[k:] + CASES[:k]
            if i >= 6:
                cases.reverse()
            pair = {}
            for side in order:
                signal.alarm(90)
                try:
                    with session(driver, side, binaries) as (evaluate, version, _):
                        pair[side] = sample(evaluate, cases)
                finally:
                    signal.alarm(0)
                print(json.dumps(dict(round=i, side=side, version=version, rows=pair[side])), flush=True)
            if args.smoke:
                print('Smoke passed: nine cases per engine.', file=sys.stderr)
                return
            pairs.append(pair)
    print('case', 'A ms', 'B ms', 'Chromium ms', 'paired %', 'B lower', 'AB/BA %', sep='\t', file=sys.stderr)
    for case in CASES:
        a, b, c = [[p[s][case]['ms'] for p in pairs] for s in 'ABC']
        delta = [100 * (y / x - 1) for x, y in zip(a, b)]
        split = [median(d for d, p in zip(delta, pairs) if ''.join(p).replace('C', '') == order)
                 for order in ('AB', 'BA')]
        print(case, *map(stats, (a, b, c, delta)), sum(d < 0 for d in delta),
              f'{split[0]:.3f}/{split[1]:.3f}', sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
