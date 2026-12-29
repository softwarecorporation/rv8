"""Replay checked DOM receiver traces in two RV8 builds and Chromium (macOS)."""

import argparse
import ctypes
import filecmp
import itertools
import json
import math
import signal
import sys
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare_callbacks import session, stats, timeout


PAGE = Path(__file__).with_name('slots.js').read_text()
CASES = [f'{op}:{n}' for op in ('child', 'id') for n in (1, 2, 3, 'large')]
CASES += ['child:random', 'create', 'nested', 'temp']
ORDERS = [''.join(p) for p in itertools.permutations('ABC')]


def sample(evaluate, get_pid, seed, keys, cpu):
    if evaluate(f'{PAGE}(false,{seed})') != '8196':
        raise ValueError('incomplete receiver setup')
    pid = get_pid()
    if not pid:
        raise ValueError('expected one renderer')
    data = {}
    for key in keys:
        count = 24576 if ':' in key else 1
        warm = 1 if count > 1 else 1024
        n = {'create': 8192, 'nested': 32768, 'temp': 16384}.get(key, 16)
        if json.loads(evaluate(f'probe.prepare("{key}",{warm})')) != [count * warm, None]:
            raise ValueError(f'{key}: invalid warmup')
        expr = f'probe.run("{key}",{n},{json.dumps(cpu is not None)})'
        if cpu:
            start = cpu(pid)
        result = evaluate(expr)
        if cpu:
            elapsed = cpu(pid) - start
        hits, ms = json.loads(result)
        if hits != n * count or evaluate(f'probe.post("{key}",{n})') != 'ok':
            raise ValueError(f'{key}: invalid result {result}')
        data[key] = {'hits': hits}
        if cpu:
            if not math.isfinite(ms) or ms <= 0 or elapsed <= 0:
                raise ValueError(f'{key}: invalid timing')
            data[key].update(page_ns=ms * 1e6 / hits, cpu_ns=elapsed / hits)
        elif ms is not None:
            raise ValueError('unexpected timer in check mode')
    if evaluate('probe.verify()') != '8196' or get_pid() != pid:
        raise ValueError('receiver or renderer changed')
    return pid, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    parser.add_argument('--check', action='store_true', help='one full-size untimed round')
    args = parser.parse_args()
    if filecmp.cmp(args.baseline, args.candidate, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.baseline, 'B': args.candidate}
    cpu = None
    if not args.check:
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        tb = (ctypes.c_uint32 * 2)()
        buf = (ctypes.c_uint64 * 32)()
        if lib.mach_timebase_info(tb):
            raise OSError('missing Mach timebase')

        def cpu(pid):
            # RUSAGE_INFO_V2: user and system ticks follow a 16-byte UUID.
            if lib.proc_pid_rusage(pid, 2, buf):
                raise OSError(f'missing renderer CPU for {pid}')
            return (buf[2] + buf[3]) * tb[0] / tb[1]

    pairs = []
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i in range(1 if args.check else 12):
            order = ORDERS[(i + i // 6) % 6]
            keys = CASES[i:] + CASES[:i]
            pair = {}
            for side in order:
                signal.alarm(90)
                try:
                    with session(driver, side, binaries) as (evaluate, version, get_pid):
                        pid, data = sample(evaluate, get_pid, i + 1, keys, cpu)
                finally:
                    signal.alarm(0)
                print(json.dumps(dict(round=i, side=side, version=version, pid=pid, data=data),
                                 allow_nan=False), flush=True)
                pair[side] = data
            pairs.append(pair)
    if args.check:
        return
    print('case', 'ns/op', 'baseline', 'candidate', 'Chromium', 'paired %', 'B lower', 'AB/BA %',
          sep='\t', file=sys.stderr)
    for key in CASES:
        for field in ('cpu_ns', 'page_ns'):
            a, b, c = [[p[s][key][field] for p in pairs] for s in 'ABC']
            delta = [100 * (y / x - 1) for x, y in zip(a, b)]
            split = [median(d for d, p in zip(delta, pairs) if ''.join(p).replace('C', '') == order)
                     for order in ('AB', 'BA')]
            print(key, field, *map(stats, (a, b, c, delta)), sum(d < 0 for d in delta),
                  f'{split[0]:.3f}/{split[1]:.3f}', sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
