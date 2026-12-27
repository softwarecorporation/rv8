"""Compare inbox selection by DOM order and stored index in fresh RV8 renderers.

Wall spans setup through the click reply and readback, including two animation
frames and preview checks. Cold adds launch/navigation. Neither includes RSS
sampling. Page stops at synchronous layout. RSS is renderer-only, not peak.
"""

import argparse
import filecmp
import json
import subprocess
import sys
import time
from pathlib import Path
from statistics import median
from time import perf_counter as clock
from urllib.parse import quote

from compare import rv8


URL = 'data:text/html,' + quote(
    '<!doctype html><style>body{margin:0}main>*{display:block;height:22px;line-height:22px}'
    'header{height:30px}section>*{display:block;height:24px;line-height:24px;background:#cef}'
    '</style><header>Inbox</header><section></section><main></main>')
ORDER = {'dom': '(x.compareDocumentPosition(y) & 4) ? -1 : 1',
         'control': 'x.num % 2000 - y.num % 2000'}
FLOW = '''(() => {
    const t = performance.now(), list = document.querySelector('main');
    const panel = document.querySelector('section'), rows = [];
    const make = i => {
        const el = document.createElement(['div','article','aside','p'][i % 4]);
        el.style.margin = '0';
        el.textContent = ['Mail','Alert','Reminder','Note'][i % 4] + ' #' + i;
        el.num = i;
        return el;
    };
    for (let i = 0; i < 2000; i++) {
        const el = make(i);
        rows.push(el);
        list.appendChild(el);
        list.appendChild(document.createTextNode(' '));
        if (i % 10 === 0) list.appendChild(document.createComment('batch'));
    }
    const initial = list.getBoundingClientRect().height, a = performance.now();
    for (let i = 0; i < 2000; i += 25)
        list.replaceChild(rows[i] = make(i + 2000), list.children[i]);
    const picked = [];
    for (let i = 0; i < 600; i++) picked.push(rows[(i * 863 + 17) % 2000]);
    const b = performance.now();
    let comparisons = 0;
    picked.sort((x, y) => { comparisons++; return SORT; });
    const c = performance.now();
    for (const el of picked) el.style.backgroundColor = '#cef';
    document.querySelector('header').textContent = picked.length + ' selected';
    for (const el of picked.slice(0, 5)) {
        const copy = document.createElement('div');
        copy.textContent = el.textContent;
        copy.onclick = () => window.chosen = copy.textContent;
        panel.appendChild(copy);
    }
    const bottom = rows[1999].getBoundingClientRect().bottom, d = performance.now();
    window.ready = false;
    requestAnimationFrame(() => requestAnimationFrame(() => { window.ready = true; }));
    return JSON.stringify([a-t, b-a, c-b, d-c, d-t, initial, bottom, comparisons, picked.map(el => el.num)]);
})()'''
PREVIEW = '''JSON.stringify([document.querySelector('header').innerText,
    ...Array.from(document.querySelector('section').children, x =>
        [x.innerText, x.getBoundingClientRect().top, x.getBoundingClientRect().height])])'''
EXPECTED = [i + 2000 if i % 25 == 0 else i for i in sorted((i * 863 + 17) % 2000 for i in range(600))]
LABELS = ['Mail #2000', 'Reminder #2', 'Alert #9', 'Note #11', 'Alert #13']


def rss(pid):
    size = int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(pid)])) / 1024
    if size <= 0:
        raise RuntimeError('missing renderer RSS')
    return size


def sample(binary, mode):
    script = FLOW.replace('SORT', ORDER[mode])
    start = clock()
    with rv8(binary, URL) as (pid, evaluate, _):
        nav = clock()
        warm = rss(pid)
        t = clock()
        setup, mutation, sort, render, page, height, bottom, count, ids = json.loads(evaluate(script))
        sync = clock()
        if (height, bottom, ids) != (44000, 44150, EXPECTED) or not count:
            raise ValueError(f'bad layout or selection: {height}, {bottom}, {count}, {ids[:10]}')
        while evaluate('String(window.ready)') != 'true':
            if clock() - t > 5:
                raise TimeoutError('waiting for preview frames')
            time.sleep(.001)
        preview = json.loads(evaluate(PREVIEW))
        if preview != ['600 selected'] + [[label, 30 + 24*i, 24] for i, label in enumerate(LABELS)]:
            raise ValueError(f'bad preview: {preview}')
        frame = clock()
        # rv8 yields partial(request, 'Evaluate'); use the same transport for input.
        evaluate.func('Click', [50, 90])
        hit = evaluate('String(window.chosen)')
        end = clock()
        if hit != LABELS[2]:
            raise ValueError(f'wrong click target: {hit}')
        loaded = rss(pid)
    return dict(launch_nav_ms=(nav-start)*1000, wall_ms=(end-t)*1000, cold_ms=(end-t+nav-start)*1000,
                sync_ms=(sync-t)*1000, frames_ms=(frame-sync)*1000, click_ms=(end-frame)*1000,
                page_ms=page, setup_ms=setup, mutation_ms=mutation, sort_ms=sort, render_ms=render,
                warm_mib=warm, loaded_mib=loaded, growth_mib=loaded-warm, comparisons=count)


def stats(values):
    return f'{median(values):.2f} [{min(values):.2f},{max(values):.2f}]'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('renderer', type=Path)
    parser.add_argument('--baseline', required=True, type=Path, metavar='FILE')
    parser.add_argument('--runs', type=int, default=10, help='pairs per mode (default: 10)')
    args = parser.parse_args()
    if args.runs < 1:
        parser.error('--runs must be positive')
    if filecmp.cmp(args.baseline, args.renderer, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.baseline.resolve(), 'B': args.renderer.resolve()}
    pairs = {mode: [] for mode in ORDER}
    for i in range(args.runs):
        for mode in (reversed(ORDER) if i % 2 else ORDER):
            pair = {}
            for side in ('BA' if i % 2 else 'AB'):
                row = pair[side] = sample(binaries[side], mode)
                print(json.dumps(dict(round=i, mode=mode, side=side, **row), allow_nan=False), flush=True)
            pairs[mode].append(pair)
    print('case', args.baseline, args.renderer, 'paired B-A', 'B lower', sep='\t', file=sys.stderr)
    for mode, rounds in pairs.items():
        for key in rounds[0]['A']:
            a, b = [[p[side][key] for p in rounds] for side in 'AB']
            delta = [y-x for x, y in zip(a, b)]
            print(mode+'/'+key, stats(a), stats(b), stats(delta), sum(d < 0 for d in delta),
                  sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
