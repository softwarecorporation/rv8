"""Compare shuffled getAttribute and hasAttribute calls in two RV8 builds and Chromium."""

import argparse
import filecmp
import itertools
import json
import math
import os
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare import rv8
from compare_attributes import Handler
from compare_overwrites import chromium, renderer_rss


ENGINES = ('baseline', 'candidate', 'Chromium')
ORDERS = list(itertools.permutations(ENGINES))
SCRIPT = Path(__file__).with_name('attribute_reads.js').read_text(encoding='utf-8')
PAGE = ('<!doctype html><meta charset=utf-8><body><script>try{' + SCRIPT +
        '}catch(e){globalThis.__rv8_wpt=JSON.stringify({error:String(e),stack:e.stack})}</script>')


class ReadHandler(Handler):
    def do_GET(self):
        if self.path == '/blank':
            self.send_html('<!doctype html><title>ready</title>')
        elif self.path.startswith('/probe.html?'):
            self.send_html(PAGE)
        else:
            self.send_error(404)


def order(seed):
    # Three blocks of six permutations, changing the starting order each block.
    return ORDERS[(seed // 2 + 3 * (seed % 2) + seed // 6) % 6]


def validate(payload, seed):
    keys = [f'{group}/{size}/{op}/{kind}' for size in (0, 1, 4, 32)
            for group in ('common', 'short', 'long') for op in ('get', 'has')
            for kind in (('hit', 'miss') if size else ('miss',))]
    state = seed + 1
    for i in range(len(keys) - 1, 0, -1):
        state = state * 16807 % 2147483647
        j = state % (i + 1)
        keys[i], keys[j] = keys[j], keys[i]
    if payload.get('N') != 30000 or list(payload['results']) != keys:
        raise ValueError(f'wrong workload or order for seed {seed}: {payload}')
    for key, (ms, total) in payload['results'].items():
        if not 0 < ms < math.inf or total != (30000 if key.endswith('/hit') else 0):
            raise ValueError((seed, key, ms, total))


def measure(binaries, rounds):
    if filecmp.cmp(binaries['baseline'], binaries['candidate'], shallow=False):
        raise ValueError('choose two different renderer builds')
    with ThreadingHTTPServer(('127.0.0.1', 0), ReadHandler) as server, sync_playwright() as driver:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f'http://localhost:{server.server_port}'
        blank = origin + '/blank'
        for seed in range(rounds):
            route = f'/probe.html?{seed}'
            for engine in order(seed):
                server.requests = []
                chrome = engine == 'Chromium'
                with (chromium(driver, blank) if chrome else rv8(binaries[engine], blank)) as session:
                    if chrome:
                        get_pid, evaluate, navigate, version = session
                    else:
                        process, evaluate, navigate = session
                        get_pid, version = lambda: process, binaries[engine]
                    if evaluate('document.title') != 'ready':
                        raise RuntimeError('blank page failed')
                    time.sleep(0.25)
                    pid = get_pid()
                    before = renderer_rss(pid)
                    start = time.perf_counter()
                    navigate(origin + route)
                    navigation = (time.perf_counter() - start) * 1000
                    result = json.loads(evaluate('globalThis.__rv8_wpt'))
                    validate(result, seed)
                    if evaluate('location.search') != f'?{seed}':
                        raise RuntimeError('wrong seed')
                    time.sleep(0.25)
                    after_pid = get_pid()
                    after = renderer_rss(after_pid)
                if server.requests != ['/blank', route] or pid != after_pid:
                    raise RuntimeError((server.requests, pid, after_pid))
                yield dict(seed=seed, engine=engine, version=version, pid=pid, after_pid=after_pid,
                           before=before, after=after, growth=after-before, navigation=navigation,
                           load=os.getloadavg()[0], N=result['N'], results=result['results'])
        server.shutdown()


def stat(values):
    return f'{median(values):.3f} [{min(values):.3f},{max(values):.3f}]'


def report(rows, rounds):
    if len(rows) != rounds * 3 or len({r['pid'] for r in rows}) != len(rows):
        raise ValueError('incomplete run or reused renderer PID')
    trials = []
    for seed in range(rounds):
        trial = {}
        for engine, row in zip(order(seed), rows[3*seed:3*seed+3], strict=True):
            if (row['seed'], row['engine']) != (seed, engine):
                raise ValueError(f'wrong engine order for seed {seed}')
            validate(row, seed)
            if (row['pid'] != row['after_pid'] or row['growth'] != row['after'] - row['before']
                    or not all(0 < row[k] < math.inf for k in ('before', 'after', 'navigation'))):
                raise ValueError(f'invalid renderer sample: {engine} seed {seed}')
            trial[engine] = row
        trials.append(trial)
    keys = sorted(rows[0]['results'])
    print(f'{len(rows)} sessions; {len(rows)*len(keys)} checked results; one-minute load',
          stat([r['load'] for r in rows]))
    if rounds == 1:
        print('Smoke check only; no comparison.')
        return
    first = [list(t).index('candidate') < list(t).index('baseline') for t in trials]

    def show(label, metric):
        a, b, c = [[metric(t[e]) for t in trials] for e in ENGINES]
        saved = [x - y for x, y in zip(a, b)]
        splits = [median(v for f, v in zip(first, saved) if f == flag) for flag in (True, False)]
        print(label, stat(a), stat(b), stat(c), stat(saved), sum(v > 0 for v in saved),
              '/'.join(f'{v:.3f}' for v in splits), f'{median(y-z for y, z in zip(b, c)):.3f}')

    print('metric baseline candidate Chromium saved(baseline-candidate) lower-count '
          'candidate-first/second candidate-minus-Chromium')
    groups = {'all': keys}
    for size in ('0', '1', '4', '32'):
        groups[size] = [k for k in keys if k.split('/')[1] == size]
    for label, selected in groups.items():
        show(label, lambda r: sum(r['results'][k][0] for k in selected))
    for name in ('navigation', 'before', 'after', 'growth'):
        show(name, lambda r: r[name])
    for size in ('0', '1', '4', '32'):
        for tag in ('get', 'has', 'hit', 'miss', 'common', 'short', 'long'):
            selected = [k for k in groups[size] if tag in k.split('/')]
            if selected:
                show(size + '-' + tag, lambda r: sum(r['results'][k][0] for k in selected))
    print('Individual cases in ns/op')
    for key in keys:
        show(key, lambda r: r['results'][key][0] * 1e6 / r['N'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    parser.add_argument('--smoke', action='store_true', help='check one seed without reporting timings')
    args = parser.parse_args()
    rounds = 1 if args.smoke else 18
    rows = []
    for row in measure({'baseline': args.baseline, 'candidate': args.candidate}, rounds):
        print(json.dumps(row), flush=True)
        rows.append(row)
    report(rows, rounds)
