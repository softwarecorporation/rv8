"""Compare two release RV8 renderers or check listener delivery in Playwright."""

import argparse
import ctypes
import hashlib
import json
import os
import platform
import signal
import tempfile
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from statistics import median
from threading import Thread

from compare import rv8

SETUP = Path(__file__).with_name('media_queries.js').read_text().strip().removesuffix(';')
MODES = {'unchanged': 300, 'crossing': 150}


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(b'<!doctype html><body>')

    def log_message(self, *args):
        pass


def emit(**data):
    print(json.dumps(data, allow_nan=False), flush=True)


@contextmanager
def renderer(binary, url):
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, TMPDIR=home, CFFIXED_USER_HOME=home,
                   DYLD_FALLBACK_LIBRARY_PATH='/usr/lib')
        for key in 'PROFILE CACHE DOWNLOADS STATE LOG TERMINAL_STATE'.split():
            env[f'SOLILOQUY_{key}_DIR'] = f'{home}/{key}'
        with rv8(binary, url, env=env) as (pid, evaluate, _):
            yield pid, evaluate


def footprint_kib(pid):
    # rusage_info_v0: UUID, seven uint64 fields, then ri_phys_footprint in bytes.
    info = (ctypes.c_uint64 * 12)()
    if ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True).proc_pid_rusage(pid, 0, info):
        raise OSError(ctypes.get_errno(), 'proc_pid_rusage')
    return info[9] / 1024


def measure(ev, n, base, *, memory_pid=None, reference=False):
    assert json.loads(ev(f'({SETUP})({n},{base})')) == [100, n, 0, False, False]
    time.sleep(.15)
    rows = []
    for i in range(8):
        wide = i % 2 == 0
        width = 220 if wide else 100
        hit = wide and base == 150
        start = time.monotonic()
        state = json.loads(ev(f'step({width})'))
        assert state == [width, wide, 0], state
        while not (reply := ev('poll()')):
            if time.monotonic() - start > 5:
                raise TimeoutError('missing final listener')
            time.sleep(.002)
        host = (time.monotonic() - start) * 1000
        events, gap = json.loads(reply)

        def event(name):
            return [name, True, wide, wide, True]

        expected = [['resize', width, wide, wide], event('onchange'),
                    ['silent', wide, wide, hit, hit], event('late'), event('direct')]
        if i == 0:
            expected.append(event('once'))
            same_cycle = event('late') in events
            if reference and not same_cycle:
                expected.remove(event('late'))
        expected.append(event('legacy'))
        assert events == expected, (events, expected)
        check = json.loads(ev('verify()'))
        assert check == [width, n, n if hit else 0, wide, wide], check
        row = dict(width=width, matched=check[2], records=len(events))
        if memory_pid:
            row['footprint_kib'] = footprint_kib(memory_pid)
        elif not reference:
            assert 0 <= gap <= host + 1, (gap, host)
            row.update(dispatch_ms=gap, host_ms=host)
        rows.append(row)
    return dict(rows=rows, same_cycle=same_cycle)


def check_reference(engine, url, n):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver:
        for mode, base in MODES.items():
            with getattr(driver, engine).launch() as browser:
                page = browser.new_page(viewport={'width': 800, 'height': 600})
                page.goto(url)
                emit(engine=engine, version=browser.version, mode=mode, lists=n,
                     **measure(page.evaluate, n, base, reference=True))


def timeout(*_):
    raise TimeoutError('renderer session')


def compare(binaries, url, args):
    hashes = []
    for binary in binaries.values():
        digest = hashlib.sha256()
        with binary.open('rb') as f:
            for chunk in iter(lambda: f.read(1048576), b''):
                digest.update(chunk)
        hashes.append(digest.hexdigest())
    if hashes[0] == hashes[1]:
        raise ValueError('choose distinct release builds')
    emit(sha256=hashes, os=platform.platform(), load=os.getloadavg(), lists=args.lists,
         pairs=args.pairs, warmup=2, footprint=args.footprint)
    signal.signal(signal.SIGALRM, timeout)
    for mode, base in MODES.items():
        results = {'A': [], 'B': []}
        for i in range(args.pairs):
            for side in ('BA' if i % 2 else 'AB'):
                signal.alarm(90)
                try:
                    with renderer(binaries[side], url) as (pid, ev):
                        before = footprint_kib(pid) if args.footprint else None
                        sample = measure(ev, args.lists, base, memory_pid=pid if args.footprint else None)
                finally:
                    signal.alarm(0)
                rows = sample['rows'][2:]
                if args.footprint:
                    sample['before_kib'] = before
                    values = dict(footprint_mib=median(r['footprint_kib'] for r in rows) / 1024,
                                  final_mib=rows[-1]['footprint_kib'] / 1024)
                else:
                    values = {k: median(r[k] for r in rows) for k in ('dispatch_ms', 'host_ms')}
                results[side].append(values)
                emit(mode=mode, pair=i+1, side=side, pid=pid, values=values, **sample)
        for key in values:
            a, b = ([r[key] for r in results[s]] for s in 'AB')
            delta = [y - x for x, y in zip(a, b)]
            emit(mode=mode, metric=key, A=median(a), B=median(b), paired_delta=median(delta),
                 paired_range=[min(delta), max(delta)])


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('checks require Python without -O')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('renderers', nargs='*', type=Path)
    parser.add_argument('--reference', choices=['chromium', 'webkit', 'firefox'])
    parser.add_argument('--footprint', action='store_true')
    parser.add_argument('--pairs', type=int, default=6)
    parser.add_argument('--lists', type=int, default=10000)
    args = parser.parse_args()
    if args.lists < 1 or args.pairs < 2 or args.pairs % 2:
        parser.error('use positive lists and even pairs >= 2')
    if args.reference:
        if args.renderers or args.footprint:
            parser.error('references only check behavior, without RV8 binaries')
    elif len(args.renderers) != 2 or (args.footprint and platform.system() != 'Darwin'):
        parser.error('supply CONTROL CANDIDATE; --footprint requires macOS')
    with HTTPServer(('127.0.0.1', 0), Page) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/'
        try:
            if args.reference:
                check_reference(args.reference, url, args.lists)
            else:
                compare(dict(zip('AB', args.renderers)), url, args)
        finally:
            server.shutdown()
    emit(passed=True)
