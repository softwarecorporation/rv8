"""Run the five checked in-page workloads published on rv8.tsc.hk on macOS."""

import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from playwright.sync_api import sync_playwright

if __package__:
    from . import compare
else:
    import compare


WORKLOADS = {
    'rows': partial(compare.batch, count=compare.ROWS),
    'table-edits': compare.table_edits,
    'article-edits': compare.article_edits,
    'javascript-feed': compare.javascript_feed,
    'wide-blocks': compare.wide_blocks,
}


def order(items, index):
    # A balanced Latin square and its reverse: twice per position and ordered pair.
    keys = list(items)
    offsets = [0, 1, -1, 2, -2]
    if index >= 5:
        offsets.reverse()
    return [keys[(index + offset) % 5] for offset in offsets]


def run(binary, rounds):
    versions = {}
    scripts = {}
    results = {
        'started': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'cpu': subprocess.check_output(['sysctl', '-n', 'machdep.cpu.brand_string'], text=True).strip(),
        'cores': os.cpu_count(), 'macOS': platform.mac_ver()[0],
        'rendererSha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
        'versions': versions, 'scriptSha256': scripts, 'runs': [],
    }
    with sync_playwright() as driver:
        engines = {
            'rv8': partial(compare.rv8, binary),
            'chromium': partial(compare.reference, driver.chromium, versions=versions),
            'webkit': partial(compare.reference, driver.webkit, versions=versions),
            'firefox': partial(compare.reference, driver.firefox, versions=versions),
            'ladybird': partial(compare.ladybird, compare.URL, versions=versions),
        }
        for i in range(rounds):
            for engine in order(engines, i):
                print(f'Round {i + 1}: {engine}', flush=True)
                previous = versions.copy()
                with engines[engine]() as (_, evaluate, navigate):
                    if engine in previous and versions[engine] != previous[engine]:
                        raise RuntimeError(f'{engine} changed versions during the run')
                    run = {'round': i + 1, 'engine': engine, 'load1': round(os.getloadavg()[0], 2), 'ms': {}}
                    for key in order(WORKLOADS, (i * 3) % 10):
                        navigate(compare.URL + '<!--' + key + '-->')
                        page = evaluate('JSON.stringify([innerWidth, innerHeight, devicePixelRatio, '
                                        'document.compatMode, document.hidden, document.querySelector("main").childNodes.length])')
                        if json.loads(page) != [800, 600, 1, 'CSS1Compat', False, 0]:
                            raise RuntimeError(f'{engine}: unexpected page state: {page}')

                        def checked(script):
                            digest = hashlib.sha256(script.encode()).hexdigest()
                            if scripts.setdefault(key, digest) != digest:
                                raise RuntimeError(f'{engine}: {key} script changed')
                            return evaluate(script)

                        measure = WORKLOADS[key]
                        measure(checked)  # One identical, fully validated warmup.
                        evaluate('document.querySelector("main").textContent = ""; 0')
                        time.sleep(0.5)
                        page_ms, _ = measure(checked)
                        if not math.isfinite(page_ms) or page_ms <= 0:
                            raise RuntimeError(f'{engine}: invalid {key} timing: {page_ms}')
                        run['ms'][key] = round(page_ms, 6)
                        print(f'  {key}: {page_ms:.3f} ms', flush=True)
                    results['runs'].append(run)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != results['rendererSha256']:
        raise RuntimeError('RV8 binary changed during the run')
    results['finished'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--smoke', action='store_true', help='check one round without exporting results')
    target.add_argument('--output', type=Path, help='write the full ten rounds to a new JSON file')
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error('output already exists')
    result = run(args.binary.resolve(strict=True), 1 if args.smoke else 10)
    if args.output:
        with args.output.open('x') as out:
            json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write('\n')
