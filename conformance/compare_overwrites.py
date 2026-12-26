"""Compare overwrites before and after exposing parsed Attr nodes in two RV8 builds and Chromium."""

import argparse
import itertools
import json
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from statistics import median

from playwright.sync_api import sync_playwright

from compare import process_snapshot, rv8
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
        rss, = [size / 1024 for p, _, size in process_snapshot() if p == pid]
        if rss <= 0:
            raise RuntimeError('missing renderer RSS')
        if not expr:
            baseline = rss
        else:
            result[label + ' ms'] = ms
        result[label + ' MiB'] = rss - baseline
    return pid, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    args = parser.parse_args()
    binaries = {'baseline': args.baseline, 'candidate': args.candidate}
    orders = list(itertools.permutations(('baseline', 'candidate', 'chromium')))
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
