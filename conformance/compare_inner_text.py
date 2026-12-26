"""Pair two release renderers, or a renderer and 'chromium', on native innerText."""

import argparse
import filecmp
import json
import math
import time
from contextlib import ExitStack
from pathlib import Path
from statistics import median

from compare import reference, rv8


SETUP = r'''(() => {
    const r = document.querySelector('main');
    r.innerHTML = '<div>A<span style="display:none">bad</span><br>B</div>' +
        '<div style="visibility:hidden">bad<span style="visibility:visible">C</span></div><p>D</p><div>E</div>';
    const check = [r.innerText];
    r.firstChild.children[0].style.display = 'inline'; check.push(r.innerText);
    r.firstChild.children[1].remove(); check.push(r.innerText);
    r.style.display = 'none'; check.push(r.innerText);
    r.style.display = 'block'; check.push(r.innerText);
    const controls = ['<table><tbody><tr><td>A</td><td>B</td></tr><tr><td>C</td><td>D</td></tr></tbody></table>',
        'a<br><br>b', 'a <span></span> b', '<pre>a  b\nc</pre>', 'X<span style="display:none"><b>Y</b></span>Z',
        '<span style="text-transform:uppercase">mix</span>', 'a<br style="display:none">b',
        'a<span style="visibility:hidden"><br></span>b'].map(html => { r.innerHTML = html; return r.innerText; });
    return JSON.stringify([innerWidth, innerHeight, check, controls]);
})()'''

FIXTURE = r'''(depth => {
    const r = document.querySelector('main'), n = 400;
    r.innerHTML = Array.from({length:n}, (_,i) => '<div>' + '<span>'.repeat(depth) +
        'item ' + i + ' example text' + '</span>'.repeat(depth) + '</div>').join('');
    let t = r.firstChild;
    while (t.firstChild) t = t.firstChild;
    const a = Array.from({length:n}, (_,i) => 'item ' + i + ' example text');
    const expected = [a.join('\n'), ['Item 0 example text', ...a.slice(1)].join('\n')];
    const flat = expected[0].replace(/\n/g, ''), tail = r.lastChild;
    window.test = (mode, count) => {
        t.data = a[0]; r.innerText;
        let err = 0, len = 0;
        const box = mode.endsWith('box');
        mode = mode.replace('box', '');
        const start = performance.now();
        for (let i = 0; i < count; i++) {
            if (mode === 'edit') t.data = i % 2 ? a[0] : 'Item 0 example text';
            if (mode === 'same') t.data = a[0];
            if (mode === 'attr') tail.setAttribute('data-x', String(i % 2));
            let s = mode === 'raw' ? r.textContent : box ? r.offsetWidth : r.innerText;
            if (box) { err += s !== 784; len += s; }
            else {
                err += s !== (mode === 'raw' ? flat : expected[+(mode === 'edit' && i % 2 === 0)]);
                len += s.length;
            }
        }
        return JSON.stringify([(performance.now() - start) * 1000 / count, err, len]);
    };
    return r.innerText === expected[0];
})'''

READS = [('read', 200), ('raw', 300), ('box', 2000)]
MUTATIONS = [('attr', 100), ('attrbox', 100), ('same', 80), ('samebox', 80), ('edit', 80), ('editbox', 80)]
CASES = [(1, *case) for case in READS + MUTATIONS] + [(8, *case) for case in READS]
RAW = sum(len(f'item {i} example text') for i in range(400))
ORDERS = ['AB', 'BA', 'BA', 'AB'] * 2


def measure(a, b, smoke):
    data = dict(A=a, B=b, smoke=smoke, sessions=[])
    with ExitStack() as stack:
        if b == 'chromium':
            from playwright.sync_api import sync_playwright
            driver = stack.enter_context(sync_playwright())
        elif filecmp.cmp(a, b, shallow=False):
            raise ValueError('choose different binaries')
        for i, order in enumerate(ORDERS[:2] if smoke else ORDERS):
            for side in order:
                engine = data[side]
                with (reference(driver.chromium) if engine == 'chromium' else rv8(engine)) as (_, evaluate, _):
                    setup = json.loads(evaluate(SETUP))
                    rows = []
                    for depth, mode, count in CASES:
                        if mode == 'read' and evaluate(f'{FIXTURE}({depth})') not in (True, 'true'):
                            raise ValueError(f'{side}: incorrect fixture at depth {depth}')
                        evaluate(f'test("{mode}",4)')
                        start = time.perf_counter()
                        result = json.loads(evaluate(f'test("{mode}",{count})'))
                        rows.append([depth, mode, count, *result, (time.perf_counter() - start) * 1000])
                    data['sessions'].append([i, side, setup, rows])
    return data


def span(xs):
    return f'{median(xs):.4f}[{min(xs):.4f},{max(xs):.4f}]'


def report(data):
    orders = ORDERS[:2] if data['smoke'] else ORDERS
    if (type(data['smoke']) is not bool or data['A'] == data['B'] or data['A'] == 'chromium'
            or len(data['sessions']) != len(orders) * 2):
        raise ValueError('invalid engines or incomplete pairs')
    expected = ['A\nB\nC\n\nD\n\nE', 'Abad\nB\nC\n\nD\n\nE', 'AbadB\nC\n\nD\n\nE', 'AbadBbadCDE', 'AbadB\nC\n\nD\n\nE']
    hidden = {}
    samples = {'A': [], 'B': []}
    for index, (i, side, setup, rows) in enumerate(data['sessions']):
        if (i, side) != (index // 2, orders[index // 2][index % 2]) or len(rows) != len(CASES):
            raise ValueError(f'wrong order or missing cases at session {index}')
        width, height, check, controls = setup
        if (width, height, check) != (800, 600, expected) or controls[:-2] != ['A\tB\nC\tD', 'a\n\nb', 'a b', 'a  b\nc', 'XZ', 'MIX']:
            raise ValueError(f'wrong setup: {setup}')
        br = controls[-2:]
        if (br != ['ab'] * 2 and (data[side] == 'chromium' or br != ['a\nb'] * 2)) or hidden.setdefault(side, br) != br:
            raise ValueError(f'unexpected hidden br: {br}')
        times = []
        for case, row in zip(CASES, rows):
            depth, mode, count, us, errors, total, wall_ms = row
            units = 784 if mode.endswith('box') else RAW + (0 if mode == 'raw' else 399)
            # Chromium's coarse clock can miss an entire short geometry batch.
            unresolved = data[side] == 'chromium' and mode in ('attrbox', 'samebox') and us == 0
            if ((depth, mode, count) != case or type(errors) is not int or errors != 0 or total != units * count
                    or type(wall_ms) not in (int, float) or not 0 < wall_ms < math.inf
                    or type(us) not in (int, float) or not (unresolved or 0 < us < math.inf)):
                raise ValueError(f'invalid sample {i} {side} {case}: {row}')
            times.append(us)
        samples[side].append(times)
    if hidden['A'] == ['ab'] * 2 and hidden['B'] != hidden['A']:
        raise ValueError('hidden br regression')
    print('A:', data['A'], 'B:', data['B'], 'pairs:', len(orders), 'hidden br:', hidden)
    if data['smoke']:
        print('Smoke only; all work checks passed.')
        return
    print('us/op median[min,max]; case A B paired_pct AB_pct BA_pct wins losses')
    for (depth, mode, _), a, b in zip(CASES, zip(*samples['A']), zip(*samples['B'])):
        if 0 in b:
            print(f'{depth}:{mode} below Chromium timer resolution; no comparison')
            continue
        delta = [100 * (y / x - 1) for x, y in zip(a, b)]
        print(f'{depth}:{mode}', span(a), span(b), span(delta),
              *(round(median(v for o, v in zip(orders, delta) if o == order), 3) for order in ('AB', 'BA')),
              sum(v < 0 for v in delta), sum(v > 0 for v in delta))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', nargs='?')
    parser.add_argument('candidate', nargs='?', help="renderer path or 'chromium'")
    parser.add_argument('--smoke', action='store_true', help='two pairs without a timing report')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--replay', type=Path)
    args = parser.parse_args()
    if args.replay:
        if args.baseline or args.candidate or args.output or args.smoke:
            parser.error('use --replay alone')
        data = json.loads(args.replay.read_text())
    else:
        if not args.candidate or not args.output or args.baseline == 'chromium':
            parser.error('provide BASELINE CANDIDATE --output FILE')
        data = measure(args.baseline, args.candidate, args.smoke)
        args.output.write_text(json.dumps(data) + '\n')
    report(data)
