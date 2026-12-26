"""Compare parsed attribute overwrites, text edits or textContent reads in two RV8 builds and Chromium."""

import argparse
import filecmp
import itertools
import json
import os
import struct
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from statistics import median

from playwright.sync_api import sync_playwright

from compare import URL, process_snapshot, rv8
from compare_attributes import Handler


SETUP = '''(n => {
    const main = document.querySelector('main'), counts = [0,1,2,3,5,9];
    const rows = [], owners = [], names = [], held = new Array(n/6*20);
    const values = [[],[],[]];
    let i = 0;
    for (let row = main.firstChild; row; row = row.nextSibling, i++) {
        rows.push(row);
        for (let j=0; j<counts[i%6]; j++) {
            owners.push(row); names.push('data-k'+j);
            values[0].push('first-'+j+'/'+i);
            values[1].push('s'+(i*13+7)+':'+j);
            values[2].push('held-'+(j*17+3)+'-'+i);
        }
    }
    if (i !== n || owners.length !== held.length) throw Error('shape');
    window.write = pass => {
        const v = values[pass], start = performance.now();
        for (let k=0; k<owners.length; k++) owners[k].setAttribute(names[k], v[k]);
        return String(performance.now()-start);
    };
    window.expose = () => {
        const start = performance.now();
        for (let k=0; k<owners.length; k++) held[k] = owners[k].getAttributeNode(names[k]);
        return String(performance.now()-start);
    };
    window.check = (pass, exposed) => {
        let k=0, row=main.firstChild;
        const seen = new Set();
        for (let r=0; r<n; r++, row=row.nextSibling) {
            if (row !== rows[r]) throw Error('order '+r);
            const keys=row.getAttributeNames();
            if (keys.length !== counts[r%6]) throw Error('count '+r);
            for (let c=0; c<keys.length; c++, k++) {
                const name='data-k'+c;
                const expected = [`p${r}:${c}`,`first-${c}/${r}`,`s${13*r+7}:${c}`,`held-${3+17*c}-${r}`][pass+1];
                if (keys[c] !== name || row.getAttribute(name) !== expected) throw Error('value '+k);
                if (exposed) {
                    const a=held[k];
                    if (a !== row.getAttributeNode(name) || a.ownerElement !== row ||
                        a.name !== name || a.value !== expected) throw Error('identity '+k);
                    seen.add(a);
                }
            }
        }
        if (row || k !== held.length || (exposed && seen.size !== k)) throw Error('size');
        return String(k);
    };
    return 'ready';
})'''


@contextmanager
def chromium(driver, url):
    with driver.chromium.launch(headless=True) as browser:
        tab = browser.new_page(viewport={'width': 800, 'height': 600})
        tab.goto(url)
        session = browser.new_browser_cdp_session()

        def renderer():
            # Compare single renderers. Reject ambiguous or changing process sets.
            processes = session.send('SystemInfo.getProcessInfo')['processInfo']
            pid, = [p['id'] for p in processes if p['type'] == 'renderer']
            return pid

        yield renderer, tab.evaluate, tab.goto, browser.version


def renderer_rss(pid):
    rss, = [size / 1024 for p, _, size in process_snapshot() if p == pid]
    if rss <= 0:
        raise RuntimeError('missing renderer RSS')
    return rss


def measure(get_pid, evaluate, count, early):
    if evaluate(SETUP + f'({count})') != 'ready':
        raise RuntimeError('setup failed')
    pid = get_pid()
    steps = [('parsed', None), ('first', 'write(0)'), ('second', 'write(1)'), ('third', 'write(2)')]
    steps.insert(1 if early else 3, ('expose', 'expose()'))
    result = {}
    exposed, index = False, -1
    for label, expr in steps:
        ms = float(evaluate(expr)) if expr else None
        if label == 'expose':
            exposed = True
        elif expr:
            index += 1
        if evaluate(f'check({index}, {json.dumps(exposed)})') != str(count // 6 * 20):
            raise RuntimeError(f'incomplete check after {label}')
        if count == 300:
            continue
        if expr and not 0 < ms < float('inf'):
            raise RuntimeError(f'invalid {label} time: {ms}')
        time.sleep(0.25)
        if get_pid() != pid:
            raise RuntimeError('renderer changed')
        rss = renderer_rss(pid)
        if not expr:
            baseline = rss
        else:
            result[label + ' ms'] = ms
        result[label + ' MiB'] = rss - baseline
    return pid, result


MID = 'é中🚀' * 512
EDITS = {
    'midpoint': (MID, 'A', 'B', MID),
    'island': ('a' * 1365, '中' * 1365, '界' * 1365, 'b' * 1366),
    'mirror': ('a' * 1366, '中' * 1365, '界' * 1365, 'b' * 1365),
    'ascii': ('abcd' * 512, 'A', 'B', 'abcd' * 512),
    'split': ('a' * 2047 + '\ud83d', '', 'B', '\ude80' + 'b' * 2047),
    'high': ('x\ud800yz' * 512, 'A', 'B', 'x\ud800yz' * 512),
    'low': ('x\udc00yz' * 512, 'A', 'B', 'x\udc00yz' * 512),
}
EDIT = r'''(([left,a,b,right],n) => {
    const node = document.createTextNode(left+a+right), pos = left.length;
    const inside = document.createRange(), tail = document.createRange();
    inside.setStart(node,pos);
    inside.setEnd(node,pos+a.length);
    tail.setStart(node,pos+a.length+1);
    tail.setEnd(node,node.length);
    if (node.data !== left+a+right || inside.endOffset !== pos+a.length ||
        tail.startOffset !== pos+a.length+1) throw Error('bad setup');
    const start = performance.now();
    for (let i=0;i<n;i++) {
        if (i%2) node.replaceData(pos,b.length,a);
        else node.replaceData(pos,a.length,b);
    }
    const ms = performance.now()-start;
    const s = node.data;
    if (node.length !== s.length || node.nodeValue !== s || node.textContent !== s ||
        node.substringData(0,node.length) !== s) throw Error('inconsistent getters');
    const offsets = [];
    for (const r of [inside,tail]) {
        if (r.startContainer !== node || r.endContainer !== node) throw Error('lost range');
        offsets.push(r.startOffset,r.endOffset);
    }
    const units = [];
    for (let i=0;i<s.length;i++) units.push(s.charCodeAt(i));
    return JSON.stringify([ms,offsets,units]);
})'''


def units(text):
    raw = text.encode('utf-16le', 'surrogatepass')
    return list(struct.unpack(f'<{len(raw) // 2}H', raw))


def edit(evaluate, case):
    left, a, b, right = EDITS[case]
    pos = len(units(left))
    for n in (90, 2999):
        ms, offsets, actual = json.loads(evaluate(f'{EDIT}({json.dumps(EDITS[case])},{n})'))
        body = b if n % 2 else a
        expected = units(left + body + right)
        if actual != expected or offsets != [pos, pos, pos + len(units(body)) + 1, len(expected)]:
            raise RuntimeError(f'{case}: wrong UTF-16 units or Range offsets after {n} edits')
        if not 0 <= ms < float('inf') or (n == 2999 and not ms):
            raise RuntimeError(f'{case}: invalid timer {ms}')
    return ms


ASCII_PAIR = ['first-0123456789', 'second-ABCDEFGHI']
READS = {
    'one': [''.join(ASCII_PAIR)],
    'ascii2': ASCII_PAIR,
    'wide': [ASCII_PAIR[0], '中é🚀' * 4],
    'low': ['\udc00abc' * 4, '日月🚀' * 4],
    'high': ['日月🚀' * 4, 'abc\ud800' * 4],
    'deep': ASCII_PAIR,
    'empty': [],
    'emptyNodes': ['', '', ''],
    'many': [f'{i:02d}abcdef' for i in range(32)],
}
READ = r'''((pieces, deep, n) => {
    const root = document.createElement('div'), links = [], expected = pieces.join('');
    function add(parent, node) {
        parent.appendChild(node);
        links.push([parent, node, parent.childNodes.length-1]);
        return node;
    }
    const texts = pieces.map(s => {
        let p = root;
        if (deep) for (let i=0; i<8; i++) p = add(p, document.createElement('span'));
        return add(p, document.createTextNode(s));
    });
    if (root.textContent !== expected) throw Error('setup');
    function read(count) {
        let sum = 0, last;
        const start = performance.now();
        for (let i=0; i<count; i++) {
            last = root.textContent;
            sum += last.length + (last.charCodeAt(i & 31) | 0);
        }
        const ms = performance.now()-start;
        if (last !== expected || root.textContent !== expected) throw Error('full string');
        for (const [parent,node,index] of links) {
            if (parent.childNodes[index] !== node || node.parentNode !== parent) throw Error('identity');
        }
        if (root.childNodes.length !== pieces.length || texts.some((t,i) => t.data !== pieces[i]))
            throw Error('children');
        return [ms, sum, Array.from({length:last.length}, (_,i) => last.charCodeAt(i))];
    }
    return JSON.stringify([read(4096), read(n)]);
})'''


def read_text(evaluate, case):
    pieces = READS[case]
    expected = units(''.join(pieces))
    deep = json.dumps(case == 'deep')
    runs = json.loads(evaluate(f'{READ}({json.dumps(pieces)},{deep},98304)'))
    for n, (ms, checksum, actual) in zip((4096, 98304), runs, strict=True):
        if actual != expected or checksum != n * len(expected) + n // 32 * sum(expected[:32]):
            raise RuntimeError(f'{case}: wrong UTF-16 units or checksum after {n} reads')
        if not 0 <= ms < float('inf') or (n == 98304 and not ms):
            raise RuntimeError(f'{case}: invalid timer {ms}')
    return ms


def compare_text(binaries, orders, *, reads):
    if filecmp.cmp(binaries['baseline'], binaries['candidate'], shallow=False):
        raise ValueError('choose two different renderer builds')
    url = URL if reads else 'data:text/html,<!doctype html><title>offset-ready</title>'
    fixtures, run = (READS, read_text) if reads else (EDITS, edit)
    results = defaultdict(list)
    pids = set()
    loads = []
    with sync_playwright() as driver:
        for i in range(18):
            cases = list(fixtures)
            shift = i % len(cases)
            cases = cases[shift:] + cases[:shift]
            # Reads reverse the second set of nine rotations. Edits alternate each round.
            reverse = i >= len(READS) if reads else i % 2
            if reverse:
                cases.reverse()
            for name in orders[(i % 6 + i // 6) % 6]:
                chrome = name == 'chromium'
                with (chromium(driver, url) if chrome else rv8(binaries[name], url)) as session:
                    if chrome:
                        get_pid, evaluate, _, version = session
                        pid = get_pid()
                    else:
                        pid, evaluate, _ = session
                        version = binaries[name]
                    if pid in pids:
                        raise RuntimeError(f'reused renderer PID {pid}')
                    pids.add(pid)
                    if not reads and evaluate('document.title') != 'offset-ready':
                        raise RuntimeError('navigation failed')
                    time.sleep(0.25)
                    before = renderer_rss(pid)
                    sample = {case: run(evaluate, case) for case in cases}
                    start = time.monotonic()
                    time.sleep(0.25)
                    after = renderer_rss(pid)
                    # The read protocol waits another 750 ms after sampling RSS.
                    time.sleep(0.75 if reads else max(0, 1 - (time.monotonic() - start)))
                    settled = renderer_rss(pid)
                    if chrome and get_pid() != pid:
                        raise RuntimeError('renderer changed')
                    if not reads and evaluate('document.title') != 'offset-ready':
                        raise RuntimeError('page changed')
                sample['total'] = sum(sample.values())
                if reads:
                    loads.append(os.getloadavg()[0])
                    sample.update(before=before, after=after, settled=settled, growth=settled - before)
                else:
                    sample.update(growth_250ms=after - before, growth_1s=settled - before)
                print(i + 1, name, version, pid, before, json.dumps(sample), flush=True)
                for key, value in sample.items():
                    results[key, name].append(value)

    def stats(values):
        return f'{median(values):.3f} [{min(values):.3f},{max(values):.3f}]'

    if reads:
        print('load', stats(loads))
        print('Median [min,max]: page ms or renderer RSS in MiB. Growth = settled - before.')
    else:
        print('Median [min,max]: page ms or renderer RSS growth in MiB.')
    print('Case, baseline, candidate, Chromium, paired candidate - baseline, lower candidate count' +
          (', paired % change, candidate/Chromium' if reads else ''))
    memory = ('before', 'after', 'settled', 'growth') if reads else ('growth_250ms', 'growth_1s')
    for key in (*fixtures, 'total', *memory):
        a, b, c = (results[key, name] for name in ('baseline', 'candidate', 'chromium'))
        changes = [y - x for x, y in zip(a, b, strict=True)]
        extra = ['-', '-'] if reads else []
        if reads and key != 'growth':
            extra = [stats([100 * d / x for d, x in zip(changes, a, strict=True)]),
                     stats([y / z for y, z in zip(b, c, strict=True)])]
        print(key, *map(stats, (a, b, c, changes)),
              f'lower in {sum(d < 0 for d in changes)}/{len(changes)}', *extra)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    text = parser.add_mutually_exclusive_group()
    text.add_argument('--text-offsets', action='store_true', help='compare seven UTF-16 edit cases')
    text.add_argument('--text-reads', action='store_true', help='compare nine textContent read cases')
    args = parser.parse_args()
    binaries = {'baseline': args.baseline, 'candidate': args.candidate}
    orders = list(itertools.permutations(('baseline', 'candidate', 'chromium')))
    if args.text_offsets or args.text_reads:
        return compare_text(binaries, orders, reads=args.text_reads)
    results = defaultdict(list)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server, sync_playwright() as driver:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f'http://127.0.0.1:{server.server_port}'
        warm = origin + '/warm'
        for i in range(12):
            for early in (bool(i % 2), not bool(i % 2)):
                # Each order occurs twice per arm. Alternate which arm goes first.
                order = orders[(i // 2 + 3 * (i % 2) + 2 * early) % 6]
                arm = 'early' if early else 'late'
                for name in reversed(order) if i >= 6 else order:
                    server.requests = []
                    chrome = name == 'chromium'
                    with (chromium(driver, warm) if chrome else rv8(binaries[name], warm)) as session:
                        if chrome:
                            get_pid, evaluate, navigate, version = session
                        else:
                            process, evaluate, navigate = session
                            get_pid, version = lambda: process, binaries[name]
                        measure(get_pid, evaluate, 300, early)
                        navigate(origin + '/measured')
                        pid, sample = measure(get_pid, evaluate, 3000, early)
                    if server.requests != ['/warm', '/measured']:
                        raise RuntimeError(f'unexpected requests: {server.requests}')
                    print(i + 1, arm, name, version, pid, json.dumps(sample), flush=True)
                    for key, value in sample.items():
                        results[arm, key, name].append(value)
        server.shutdown()
    print('Median [min, max]. Memory is renderer RSS growth since parsing.')
    for (arm, key, name), values in results.items():
        print(f'{arm} {key} {name}: {median(values):.3f} [{min(values):.3f}, {max(values):.3f}]')
        if name == 'candidate':
            changes = [b - a for a, b in zip(results[arm, key, 'baseline'], values, strict=True)]
            print(f'  paired change: {median(changes):+.3f}, lower in {sum(x < 0 for x in changes)}/12')


if __name__ == '__main__':
    main()
