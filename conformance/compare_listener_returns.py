"""Compare discarded listener returns on macOS: BASELINE CANDIDATE, or replay one JSONL file.

Wall and renderer CPU are ns/dispatch (CPU includes Evaluate). Paired changes are
percent except for RSS: B minus A in KiB after equal work, not peak or live heap.
"""

import argparse
import ctypes
import hashlib
import itertools
import json
import math
import signal
import subprocess
import sys
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare_callbacks import session, timeout


PAGE = Path(__file__).with_name('listener_returns.js').read_text()
CASES = 'empty void number shared fresh object'.split()
ORDERS = [''.join(p) for p in itertools.permutations('ABC')] * 2
CONTROLS = [['once', 'get', 'inner', 'restored', 'get', 'outer', 'continued'], 1]


def schedule():
    for i, order in enumerate(ORDERS):
        shift = i % len(CASES)
        probes = ['fresh', 'void'] if i % 2 else ['void', 'fresh']
        for side in order:
            yield i, order, side, CASES[shift:] + CASES[:shift], probes


def rss(pid):
    size = int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(pid)]))
    if size <= 0:
        raise ValueError('missing renderer RSS')
    return size


def measure(binaries):
    hashes = {s: hashlib.sha256(Path(p).read_bytes()).hexdigest() for s, p in binaries.items()}
    if hashes['A'] == hashes['B']:
        raise ValueError('choose different renderer builds')
    lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    tb = (ctypes.c_uint32 * 2)()
    buf = (ctypes.c_uint64 * 32)()
    if lib.mach_timebase_info(tb):
        raise OSError('missing Mach timebase')

    def cpu(pid):
        # RUSAGE_INFO_V2: user and system ticks follow the UUID.
        if lib.proc_pid_rusage(pid, 2, buf):
            raise OSError(f'missing renderer CPU for {pid}')
        return (buf[2] + buf[3]) * tb[0] / tb[1]

    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i, order, side, cases, probes in schedule():
            signal.alarm(90)
            try:
                with session(driver, side, binaries) as (evaluate, version, get_pid):
                    pid = get_pid()
                    controls = json.loads(evaluate(PAGE))
                    if not pid or controls != CONTROLS:
                        raise ValueError(f'{side}: renderer or listener controls failed')
                    yield dict(i=i, order=order, side=side, pid=pid, version=hashes.get(side, version), controls=controls)
                    for case in cases:
                        warm = json.loads(evaluate(f'test("{case}",0,512)'))
                        if warm['n'] != 512 or warm['hits'] != (0 if case == 'empty' else 4096):
                            raise ValueError(f'{case}: invalid warmup')
                        start = cpu(pid)
                        sample = json.loads(evaluate(f'test("{case}",80,0)'))
                        yield dict(i=i, side=side, case=case, cpu_ns=(cpu(pid) - start) / sample['n'], **sample)
                    for case in probes:
                        before = rss(pid)
                        sample = json.loads(evaluate(f'test("{case}",0,8192)'))
                        yield dict(i=i, side=side, rss_case=case, delta_kib=rss(pid) - before, **sample)
                    if get_pid() != pid:
                        raise ValueError('renderer changed')
            finally:
                signal.alarm(0)


def report(rows):
    if len(rows) != 9 * 3 * len(ORDERS):
        raise ValueError('expected 36 complete sessions')
    versions, pids = {}, set()
    pairs = [{} for _ in ORDERS]
    records = iter(rows)
    for i, order, side, cases, probes in schedule():
        header = next(records)
        pid = header['pid']
        if ((header['i'], header['order'], header['side']) != (i, order, side) or
                header['controls'] != CONTROLS or type(pid) is not int or pid <= 0 or pid in pids or
                not header['version'] or
                versions.setdefault(side, header['version']) != header['version']):
            raise ValueError(f'invalid session {header}')
        pids.add(pid)
        data = pairs[i][side] = {}
        for j, case in enumerate(cases + probes):
            r = next(records)
            n = r['n']
            if ((r['i'], r['side']) != (i, side) or type(n) is not int or n <= 0 or n % 128 or
                    r['hits'] != (0 if case == 'empty' else 8 * n) or not 0 <= r['elapsed'] < math.inf):
                raise ValueError(f'invalid batch {r}')
            if j >= len(cases):
                if r['rss_case'] != case or n != 8192 or type(r['delta_kib']) is not int:
                    raise ValueError(f'invalid RSS probe {r}')
                data[case, 'KiB'] = r['delta_kib']
            else:
                if r['case'] != case or r['elapsed'] < 80 or not 0 < r['cpu_ns'] < math.inf:
                    raise ValueError(f'invalid timing {r}')
                data[case, 'wall'] = r['elapsed'] * 1e6 / n
                data[case, 'cpu'] = r['cpu_ns']
    if versions['A'] == versions['B']:
        raise ValueError('identical renderer builds')

    def span(x):
        return f'{median(x):.3f}[{min(x):.3f},{max(x):.3f}]'

    print('case metric A B C paired_change AB BA B_lower', file=sys.stderr)
    for key in pairs[0]['A']:
        a, b, c = [[pair[s][key] for pair in pairs] for s in 'ABC']
        delta = [y - x if key[1] == 'KiB' else 100 * (y / x - 1) for x, y in zip(a, b)]
        split = [round(median(d for d, order in zip(delta, ORDERS) if order.replace('C', '') == ab), 3)
                 for ab in ('AB', 'BA')]
        print(*key, *map(span, (a, b, c, delta)), *split, sum(d < 0 for d in delta), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='baseline renderer or saved JSONL')
    parser.add_argument('candidate', nargs='?')
    args = parser.parse_args()
    if not args.candidate:
        with open(args.baseline) as f:
            return report(list(map(json.loads, f)))
    rows = []
    for row in measure({'A': args.baseline, 'B': args.candidate}):
        print(json.dumps(row, allow_nan=False), flush=True)
        rows.append(row)
    report(rows)


if __name__ == '__main__':
    main()
