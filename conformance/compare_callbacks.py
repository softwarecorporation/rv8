"""Measure DOM callbacks. Pass RV8 for six rounds with Chromium, WebKit and Firefox,
or baseline candidate for 18 balanced rounds with Chromium. JSON lines go to stdout,
the summary to stderr. Renderer RSS is in MiB, page times in milliseconds.
"""

import argparse
import filecmp
import itertools
import json
import math
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare import URL, process_snapshot, rv8
from compare_overwrites import chromium


CASES = {
    'hasHit': "d.hasAttribute('key47')===true",
    'hasMiss': "d.hasAttribute('key48')===false",
    'getHit': "d.getAttribute('key47')==='ok'",
    'getMiss': "d.getAttribute('key48')===null",
    'ascii': 'd.textContent===value',
    'mixed': 'd.textContent===value',
    'boolean': "d.getAttribute(true)==='x'",
    'object': 'd.firstChild===t',
    'nested': "d.getAttribute(key)==='ok'",
}
SCRIPT = r'''((mixed,nested)=>{
 const d=document.createElement('div'),inner=document.createElement('span');
 const value=mixed?'Zé中🚀Aβ!'.repeat(4):'first-0123456789second-ABCDEFGHI';
 const t=d.appendChild(document.createTextNode(value));
 for(const k of ['true','key02','key03','key47'])d.setAttribute(k,k==='key47'?'ok':'x');
 inner.setAttribute('name','key47');inner.textContent='child\ud800!';
 let calls=0;
 const key={toString(){calls++;if(d.firstChild!==t||inner.textContent!=='child\ud800!')throw Error('inner');return inner.getAttribute('name')}};
 const marker={};let caught=false;
 try{d.getAttribute({toString(){if(d.getAttribute(key)!=='ok')throw Error('nested');throw marker}})}catch(e){caught=e===marker}
 if(!caught||calls!==1||d.getAttribute('key47')!=='ok'||value.length!==32)throw Error('restore');
 const other=document.createElement('div');
 other.setAttribute({toString(){return inner.getAttribute('name')}},{toString(){return inner.textContent.slice(0,5)+'中🚀'}});
 if(other.getAttribute('key47')!=='child中🚀')throw Error('nested setter');
 function read(n){let sum=0;calls=0;const start=performance.now();
 for(let i=0;i<n;i++)sum+=Number(EXPR);
 const ms=performance.now()-start;
 if(sum!==n||calls!==(nested?n:0)||d.firstChild!==t||t.parentNode!==d||t.data!==value||d.textContent!==value||d.getAttributeNames().length!==4||d.getAttribute('key47')!=='ok'||inner.textContent!=='child\ud800!')throw Error('post '+sum+' '+calls);
 return [ms,sum,calls]}
 globalThis.repeat=()=>JSON.stringify(read(262144));return JSON.stringify([read(4096),read(98304)])})'''


def measure(evaluate, key, paired):
    script = SCRIPT.replace('EXPR', CASES[key])
    checks = json.loads(evaluate(f'{script}({json.dumps(key == "mixed")},{json.dumps(key == "nested")})'))
    for n, (ms, checksum, calls) in zip((4096, 98304), checks, strict=True):
        if (type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0 or
                checksum != n or type(calls) is not int or calls != (n if key == 'nested' else 0)):
            raise ValueError(f'{key}: invalid result {checks}')
    # Coarse reference clocks can quantize an individual four-browser case to zero.
    if paired and not ms:
        raise ValueError(f'{key}: zero measured time')
    return checks


FOUR = ['RCWF', 'CFWR', 'WRFC', 'FWCR', 'RWFC', 'CFRW']


def schedule(paired):
    orders = list(itertools.permutations('ABC'))
    for i in range(18 if paired else 6):
        order = ''.join(orders[(i + i // 6) % 6]) if paired else FOUR[i]
        keys = list(CASES)
        shift = i % 9 if paired else (i % 3) * 3
        keys = keys[shift:] + keys[:shift]
        if i >= (9 if paired else 3):
            keys.reverse()
        yield i, order, keys


def content_cpu(engine):
    # macOS WebKit XPC processes need not be children of the browser.
    if sys.platform != 'darwin':
        return {}
    directory = Path(engine.executable_path).parent
    suffix = 'WebContent.Development' if engine.name == 'webkit' else '/plugin-container'
    rows = subprocess.check_output(['ps', '-axo', 'pid=,time=,comm='], text=True)
    cpu = {}
    for line in rows.splitlines():
        pid, elapsed, command = line.split(None, 2)
        if command.endswith(suffix) and directory in Path(command).parents:
            minutes, seconds = elapsed.split(':')
            cpu[int(pid)] = 60 * int(minutes) + float(seconds)
    return cpu


@contextmanager
def session(driver, name, binaries):
    if name in binaries:
        with rv8(binaries[name]) as (pid, evaluate, _):
            yield evaluate, binaries[name], lambda: pid
    elif name == 'C':
        with chromium(driver, URL) as (renderer, evaluate, _, version):
            def sole_renderer():
                try:
                    return renderer()
                except ValueError:  # CDP reported zero or multiple renderer processes.
                    return None

            yield evaluate, version, sole_renderer
    else:
        engine = driver.webkit if name == 'W' else driver.firefox
        with engine.launch(headless=True) as browser:
            page = browser.new_page(viewport={'width': 800, 'height': 600})
            page.goto(URL)
            yield page.evaluate, browser.version, None


def sample(driver, name, binaries, keys):
    def snapshot(delay):
        time.sleep(delay)
        return {p: rss / 1024 for p, _, rss in process_snapshot() if rss > 0}

    engine = {'W': driver.webkit, 'F': driver.firefox}.get(name)
    existing = set(content_cpu(engine)) if engine else set()
    cpu = {}
    with session(driver, name, binaries) as (evaluate, version, renderer):
        pid = renderer() if renderer else None
        before = snapshot(0.25)
        checks = {k: measure(evaluate, k, 'A' in binaries) for k in keys}
        after = snapshot(0.25)
        settled = snapshot(0.75)
        if renderer and renderer() != pid:
            pid = None
        if engine:
            start = content_cpu(engine)
            candidates = start.keys() - existing
            if candidates:
                evaluate('(()=>{const t=performance.now();while(performance.now()-t<400){}return true})()')
                end = content_cpu(engine)
                if candidates == end.keys() - existing:
                    cpu = {p: round(end[p] - start[p], 3) for p in candidates}
                    active = [p for p, delta in cpu.items() if delta >= 0.30]
                    if len(active) == 1 and all(0 <= t < 0.10 for p, t in cpu.items() if p != active[0]):
                        pid = active[0]
        if any(pid not in snap for snap in (before, after, settled)):
            pid = None
    ms = {k: v[1][0] for k, v in checks.items()}
    if not sum(ms.values()):
        raise ValueError('no measurable page time')
    return dict(engine=name, version=version, pid=pid, ms=ms, checks=checks, cpu=cpu,
                before=before.get(pid), after=after.get(pid), settled=settled.get(pid), load=os.getloadavg()[0])


def stats(values):
    if None in values:
        return ''
    return f'{median(values):.3f} [{min(values):.3f},{max(values):.3f}]'


def report(rows, paired):
    def emit(*fields):
        print(*fields, sep='\t', file=sys.stderr)

    names = 'ABC' if paired else 'RCWF'
    orders = [order for _, order, _ in schedule(paired)]
    emit('orders', *orders, 'load', stats([r['load'] for r in rows]))
    labels = ['A baseline', 'B candidate', 'C Chromium', 'B-A', 'negative pairs', '% paired',
              'B earlier/later', '5th/14th'] if paired else ['R RV8', 'C Chromium', 'W WebKit', 'F Firefox']
    emit('case', *labels)
    for r in rows:
        r.update(r['ms'], total=sum(r['ms'].values()))
        r['growth'] = r['settled'] - r['before'] if r['before'] and r['settled'] else None
    for key in (*CASES, 'total', 'before', 'after', 'settled', 'growth'):
        columns = [[r[key] for r in rows if r['engine'] == name] for name in names]
        extra = [''] * 5 if paired else []
        if paired and all(None not in col for col in columns[:2]):
            a, b, _ = columns
            diff = [y - x for x, y in zip(a, b, strict=True)]
            pct = stats([100 * d / x for d, x in zip(diff, a)]) if key != 'growth' else '-'
            split = [median(d for d, o in zip(diff, orders, strict=True) if (o.index('B') < o.index('A')) == first)
                     for first in (True, False)]
            ranked = sorted(diff)
            extra = [stats(diff), sum(d < 0 for d in diff), pct, f'{split[0]:.3f}/{split[1]:.3f}',
                     f'{ranked[4]:.3f}/{ranked[13]:.3f}']
        emit(key, *map(stats, columns), *extra)


def timeout(*_):
    raise TimeoutError('callback session exceeded 90 seconds')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('renderer', help='RV8 renderer, or baseline when comparing two builds')
    parser.add_argument('candidate', nargs='?')
    args = parser.parse_args()
    paired = args.candidate is not None
    if paired and filecmp.cmp(args.renderer, args.candidate, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.renderer, 'B': args.candidate} if paired else {'R': args.renderer}
    rows = []
    pids = set()
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i, order, keys in schedule(paired):
            for name in order:
                signal.alarm(90)
                try:
                    row = dict(round=i, order=order, **sample(driver, name, binaries, keys))
                finally:
                    signal.alarm(0)
                if row['pid'] is not None:
                    if row['pid'] in pids:
                        raise RuntimeError(f'reused renderer PID {row["pid"]}')
                    pids.add(row['pid'])
                print(json.dumps(row, allow_nan=False), flush=True)
                rows.append(row)
    report(rows, paired)


if __name__ == '__main__':
    main()
