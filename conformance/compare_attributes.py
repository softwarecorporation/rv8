"""Compare checked attribute navigation or grouped DOM operations in fresh sessions."""

import argparse
import json
import threading
import time
from collections import defaultdict
from contextlib import ExitStack
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from statistics import median

from compare import reference, rv8, tree_rss


COUNTS = (0, 1, 2, 3, 5, 9)
PAGE = '''</main><script>
const mode = location.pathname.slice(1), counts = [0,1,2,3,5,9];
const root = document.querySelector('main');
if (mode !== 'parsed') {
    const fragment = document.createDocumentFragment();
    for (let i = 0; i < 3000; i++) {
        const row = document.createElement('span');
        for (let j = 0; j < counts[i % 6]; j++) {
            const name = 'data-k' + j, value = 'v' + i;
            if (mode === 'dom') {
                const attr = document.createAttribute(name);
                attr.value = value;
                row.setAttributeNode(attr);
            } else row.setAttribute(name, value);
        }
        row.textContent = 'row';
        fragment.appendChild(row);
    }
    root.appendChild(fragment);
}
let i = 0;
for (let row = root.firstChild; row; row = row.nextSibling, i++) {
    const names = row.getAttributeNames();
    if (names.length !== counts[i % 6]) throw Error('count ' + i);
    for (let j = 0; j < names.length; j++) {
        if (names[j] !== 'data-k' + j || row.getAttribute(names[j]) !== 'v' + i)
            throw Error('name or value ' + i);
    }
}
document.title = 'PASS ' + mode + ' ' + i;
</script>'''

CONTROL = '''<script>
const seen = [];
customElements.define('x-batch', class extends HTMLElement {
    static get observedAttributes() { return ['a','b'] }
    constructor() { super(); seen.push('new' + this.attributes.length) }
    attributeChangedCallback(name, old, value) { seen.push(name + value) }
});
</script><x-batch a="1" b="2" a="ignored"></x-batch><script>
const x = document.querySelector('x-batch'), a = x.getAttributeNode('a');
if (seen.join() !== 'new0,a1,b2' || a !== x.attributes[0] || a.ownerElement !== x || a.value !== '1')
    throw Error('reactions or identity');
x.setAttribute('c', '3');
x.setAttribute('a', 'changed');
if (a !== x.getAttributeNode('a') || a.value !== 'changed') throw Error('replacement');
x.removeAttributeNode(a);
if (a.ownerElement !== null) throw Error('detach');
x.setAttributeNode(a);
if (x.getAttributeNames().join() !== 'b,c,a') throw Error('order');
x.setAttributeNS('urn:test', 'p:a', 'other');
if (x.getAttributeNS('urn:test', 'a') !== 'other' || x.getAttribute('a') !== 'changed')
    throw Error('namespace');
document.title = 'PASS check';
</script>'''


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/blank':
            body = '<!doctype html><title>READY</title><main></main>'
        elif self.path == '/check':
            body = '<!doctype html><body>' + CONTROL
        elif self.path in ('/warm', '/measured'):
            count = 300 if self.path == '/warm' else 3000
            markup = ''.join('<span' + ''.join(f' data-k{j}="p{i}:{j}"' for j in range(COUNTS[i % 6]))
                             + '>row</span>' for i in range(count))
            body = '<!doctype html><title>parsed</title><main>' + markup + '</main>'
        elif self.path in ('/parsed', '/script', '/dom'):
            markup = ''
            if self.path == '/parsed':
                markup = ''.join('<span' + ''.join(f' data-k{j}="v{i}"' for j in range(COUNTS[i % 6]))
                                 + '>row</span>' for i in range(3000))
            body = '<!doctype html><title>RUN</title><main>' + markup + PAGE
        else:
            self.send_error(404)
            return
        self.send_html(body)

    def send_html(self, body):
        self.server.requests.append(self.path)
        data = body.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def navigation(evaluate, navigate, route, origin):
    target = origin + '/' + route
    start = time.perf_counter()
    navigate(target)
    loaded = time.perf_counter()
    title = evaluate('document.title')
    end = time.perf_counter()
    expected = 'PASS check' if route == 'check' else f'PASS {route} 3000'
    if title != expected or evaluate('location.href') != target:
        raise RuntimeError(f'{target}: {title!r}')
    if route != 'check' and evaluate('String(document.querySelector("main").childElementCount)') != '3000':
        raise RuntimeError('incorrect row count')
    return {'request': (end - start) * 1000, 'navigation': (loaded - start) * 1000,
            'title read': (end - loaded) * 1000}


def phases(evaluate, route, count):
    # Group calls so the page clock is read once per phase, never per attribute.
    result = evaluate('''((dom, n) => {
        const root = document.querySelector('main'), counts = [0,1,2,3,5,9], m = n / 6 * 20;
        const rows = new Array(n), owners = new Array(m), keys = new Array(m), values = new Array(m);
        const attrs = new Array(m), lists = new Array(n), fragment = document.createDocumentFragment();
        const times = {};
        let k = 0, start = performance.now(), last = start;
        function mark(label) { const t = performance.now(); times[label] = t - last; last = t }
        for (let i = 0; i < n; i++) for (let j = 0; j < counts[i % 6]; j++, k++) {
            owners[k] = i; keys[k] = 'data-k' + j; values[k] = 'v' + i;
        }
        if (k !== m) throw Error('write count');
        mark('prepare');
        for (let i = 0; i < n; i++) rows[i] = document.createElement('span');
        mark('createElement');
        if (dom) {
            for (let i = 0; i < m; i++) attrs[i] = document.createAttribute(keys[i]);
            mark('createAttribute');
            for (let i = 0; i < m; i++) attrs[i].value = values[i];
            mark('value');
            for (let i = 0; i < m; i++) {
                if (rows[owners[i]].setAttributeNode(attrs[i]) !== null) throw Error('unexpected replacement');
            }
            mark('setAttributeNode');
        } else {
            for (let i = 0; i < m; i++) rows[owners[i]].setAttribute(keys[i], values[i]);
            mark('setAttribute');
        }
        for (const row of rows) row.textContent = 'row';
        mark('text');
        for (const row of rows) fragment.appendChild(row);
        mark('fragment');
        root.appendChild(fragment);
        mark('insert');
        let row = root.firstChild;
        for (let i = 0; i < n; i++, row = row.nextSibling) if (row !== rows[i]) throw Error('row order');
        if (row) throw Error('extra rows');
        mark('walk');
        for (let i = 0; i < n; i++) {
            const names = lists[i] = rows[i].getAttributeNames();
            if (names.length !== counts[i % 6]) throw Error('attribute count');
            for (let j = 0; j < names.length; j++) if (names[j] !== 'data-k' + j) throw Error('name');
        }
        mark('names');
        k = 0;
        for (let i = 0; i < n; i++) for (const name of lists[i]) {
            if (rows[i].getAttribute(name) !== values[k++]) throw Error('value');
        }
        if (k !== m) throw Error('read count');
        mark('read');
        times.total = last - start;
        window.inspectAttrs = () => {
            const seen = new Set();
            for (let i = 0; i < m; i++) {
                const owner = rows[owners[i]], a = owner.getAttributeNode(keys[i]);
                if (a !== owner.getAttributeNode(keys[i]) || (dom && a !== attrs[i]) ||
                    a.ownerElement !== owner || a.value !== values[i] || a.name !== keys[i]) throw Error('identity');
                seen.add(a);
            }
            return String(seen.size === m && root.textContent === 'row'.repeat(n));
        };
        return JSON.stringify(times);
    })(''' + json.dumps(route == 'dom') + ',' + str(count) + ')')
    times = json.loads(result)
    if min(times.values()) < 0 or (count == 3000 and not times['total'] > 0):
        raise RuntimeError(f'invalid phase timings: {result}')
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary')
    parser.add_argument('--phases', action='store_true', help='group writes instead of timing navigation')
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument('--engines', nargs='+', choices=['chromium', 'firefox', 'webkit'], default=['chromium'])
    targets.add_argument('--baseline', help='use a second RV8 renderer instead of Playwright')
    args = parser.parse_args()
    routes = ['dom', 'script'] if args.phases else ['parsed', 'script', 'dom', 'check']
    results = defaultdict(list)
    with ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), Handler))
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        blank = origin + '/blank'
        runners = {'RV8': partial(rv8, args.binary, blank)}
        if args.baseline:
            runners['baseline'] = partial(rv8, args.baseline, blank)
        else:
            from playwright.sync_api import sync_playwright
            driver = stack.enter_context(sync_playwright())
            for name in args.engines:
                runners[name] = partial(reference, getattr(driver, name), blank)
        others = list(runners)[1:]
        for i in range(10 if args.phases else 8):
            offset = i % len(routes)
            for route in routes[offset:] + routes[:offset]:
                j = (i // 2 + routes.index(route)) % len(others)
                order = ['RV8'] + others[j:] + others[:j]
                for name in reversed(order) if i % 2 else order:
                    server.requests.clear()
                    with runners[name]() as (pid, evaluate, navigate):
                        if evaluate('document.title') != 'READY' or evaluate('location.href') != blank:
                            raise RuntimeError('blank page did not load')
                        if args.phases:
                            phases(evaluate, route, 300)
                            if evaluate('inspectAttrs()') != 'true':
                                raise RuntimeError('warmup identity check failed')
                            evaluate("window.inspectAttrs = null; document.querySelector('main').textContent = ''")
                        delay = 0.25 if args.phases else 0.5
                        time.sleep(delay)
                        if pid is not None:
                            before, _ = tree_rss(pid)
                        sample = phases(evaluate, route, 3000) if args.phases else navigation(evaluate, navigate, route, origin)
                        time.sleep(delay)
                        if pid is not None:
                            after, _ = tree_rss(pid)
                            sample['RSS growth'] = after - before
                        if args.phases and evaluate('inspectAttrs()') != 'true':
                            raise RuntimeError('attribute identity check failed')
                    expected = ['/blank'] if args.phases else ['/blank', '/' + route]
                    if server.requests != expected:
                        raise RuntimeError(f'unexpected requests: {server.requests}')
                    print(i + 1, route, name, json.dumps(sample), flush=True)
                    for key, value in sample.items():
                        results[route, name, key].append(value)
    print('Median [min, max] in ms, RSS growth in MiB. WebKit XPC memory excluded.')
    for (route, name, key), values in results.items():
        print(f'{route} {name} {key}: {median(values):.2f} [{min(values):.2f}, {max(values):.2f}]')


if __name__ == '__main__':
    main()
