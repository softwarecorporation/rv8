"""macOS: python3 conformance/compare.py target/release/rv8-conformance-renderer

Requires Python Playwright and its cached Chromium headless shell. Each sample
starts a fresh process, opens one 800x600 page, warms it up and measures one
batch. Neither timer includes launch or navigation. The page timer measures
synchronous DOM work, not paint; the round trip includes the automation API.
RSS is a snapshot, not peak or private memory. It counts shared pages more
than once and compares a standalone RV8 renderer with a whole headless browser.
"""

import argparse
import json
import os
import subprocess
import time
from contextlib import contextmanager
from statistics import median

from playwright.sync_api import sync_playwright


URL = 'data:text/html,<!doctype html><main></main>'
ROWS = 5000
SCRIPT = """(n => {
    const root = document.querySelector('main');
    const start = performance.now();
    for (let i = 0; i < n; i++) {
        const row = document.createElement('div');
        row.setAttribute('data-index', String(i));
        row.textContent = 'row ' + i;
        root.appendChild(row);
    }
    const rows = document.querySelectorAll('main div[data-index]');
    let sum = 0;
    for (let i = 0; i < rows.length; i++) {
        const value = rows[i].getAttribute('data-index');
        if (value !== String(i) || rows[i].textContent !== 'row ' + i)
            throw new Error('incorrect DOM at ' + i);
        sum += Number(value);
    }
    return JSON.stringify([performance.now() - start, rows.length, sum]);
})"""


def process_snapshot():
    snapshot = subprocess.check_output(['ps', '-axo', 'pid=,ppid=,rss='], text=True)
    return [tuple(map(int, line.split())) for line in snapshot.splitlines()]


def tree_rss(pid):
    snapshot = process_snapshot()
    family = {pid}
    while children := {p for p, parent, _ in snapshot if parent in family} - family:
        family.update(children)
    rss = {p: size for p, _, size in snapshot if p in family}
    if not rss[pid]:
        raise RuntimeError('missing resident memory for process ' + str(pid))
    return sum(rss.values()) / 1024, len(rss)


@contextmanager
def rv8(binary):
    with subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as proc:
        def request(key, value):
            print(json.dumps({key: value}), file=proc.stdin, flush=True)
            for line in proc.stdout:
                if line.startswith('RV8:'):
                    reply = json.loads(line[4:])
                    if 'Err' in reply:
                        raise RuntimeError(reply['Err'])
                    return reply['Ok']
            raise RuntimeError('RV8 closed stdout without a reply')

        try:
            request('Navigate', URL)
            yield proc.pid, lambda script: request('Evaluate', script)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
        if proc.returncode:
            raise RuntimeError(f'RV8 exited with {proc.returncode}')


@contextmanager
def reference(engine):
    before = {p for p, _, _ in process_snapshot()}
    with engine.launch(headless=True) as browser:
        page = browser.new_page(viewport={'width': 800, 'height': 600})
        page.goto(URL)
        pid = None
        if engine.name == 'chromium':
            session = browser.new_browser_cdp_session()
            processes = session.send('SystemInfo.getProcessInfo')['processInfo']
            pid = next(p['id'] for p in processes if p['type'] == 'browser')
            session.detach()
        elif engine.name == 'firefox':
            # The Playwright driver is our child; its new child is the browser.
            # WebKit's macOS XPC processes are outside this tree, so omit its RSS.
            snapshot = process_snapshot()
            drivers = {p for p, parent, _ in snapshot if parent == os.getpid() and p in before}
            pid, = [p for p, parent, _ in snapshot if parent in drivers and p not in before]
        print(engine.name, browser.version)
        yield pid, page.evaluate


def batch(evaluate, count):
    script = f'{SCRIPT}({count})'
    start = time.perf_counter()
    result = evaluate(script)
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, rows, checksum = json.loads(result)
    if rows != count or checksum != count * (count - 1) // 2 or (count == ROWS and not page_ms > 0):
        raise RuntimeError(f'invalid batch: {result}')
    return page_ms, elapsed


def indexed_reads(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const rows = document.querySelectorAll('main div');
        const expected = Array.from(document.querySelector('main').children);
        let matches = 0;
        const start = performance.now();
        for (let k = 0; k < 3000; ++k)
            for (let i = 0; i < 500; ++i)
                matches += rows[i] === expected[i];
        return JSON.stringify([performance.now() - start, rows.length, expected.length, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, expected, matches = json.loads(result)
    if count != 500 or expected != 500 or matches != 1500000 or not page_ms > 0:
        raise RuntimeError(f'invalid indexed reads: {result}')
    return page_ms, elapsed


def compare(binary, playwright, engines, indexed):
    samples = {name: [] for name in ['RV8', *engines]}
    workload = '1,500,000 NodeList reads' if indexed else f'{ROWS} rows'
    print(f'{workload}, 500 warmup rows; {binary}')
    for i in range(5):
        names = list(samples)
        offset = i % len(names)
        for name in names[offset:] + names[:offset]:
            runner = rv8(binary) if name == 'RV8' else reference(getattr(playwright, name))
            with runner as (pid, evaluate):
                batch(evaluate, 500)
                if not indexed:
                    evaluate("document.querySelector('main').textContent = ''")
                time.sleep(0.5)
                if pid is not None:
                    before, _ = tree_rss(pid)
                page, trip = indexed_reads(evaluate) if indexed else batch(evaluate, ROWS)
                time.sleep(0.5)
                sample = (page, trip)
                line = f'{name} {i+1}: page {page:.2f} ms, round trip {trip:.2f} ms'
                if pid is not None:
                    after, processes = tree_rss(pid)
                    sample += (before, after, after - before)
                    line += f', tree RSS {before:.1f} -> {after:.1f} MiB (PIDs: {processes})'
                print(line, flush=True)
                samples[name].append(sample)

    print('Median [min, max]; all batches validated. No launch, navigation or paint timing.')
    print('Summed RSS can double-count shared pages: standalone renderer vs whole headless browser.')
    for name, runs in samples.items():
        print(name)
        for label, values in zip(('page ms', 'round trip ms', 'warm RSS MiB',
                                  'loaded RSS MiB', 'RSS change MiB'), zip(*runs)):
            print(f'  {label}: {median(values):.2f} [{min(values):.2f}, {max(values):.2f}]')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary')
    parser.add_argument('--indexed', action='store_true', help='measure NodeList reads on the warmup DOM')
    parser.add_argument('--engines', nargs='+', choices=['chromium', 'webkit', 'firefox'],
                        default=['chromium'])
    args = parser.parse_args()
    with sync_playwright() as driver:
        compare(args.binary, driver, args.engines, args.indexed)
