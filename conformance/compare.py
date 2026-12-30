"""macOS: python3 conformance/compare.py target/release/rv8-conformance-renderer

Ladybird uses its packaged WebDriver. Other reference engines need Python Playwright.
Use --baseline for RV8 alone. Each sample
starts a fresh process, opens one 800x600 page, warms it up and measures one
batch, or --cached-import-batches batches in the same session for --cached-imports.
Repeated import batches each create a fresh graph; reported times are batch totals.
Neither timer includes launch or top-level navigation. The page timer measures
synchronous page work except for stream consumption, Blob reads, imports, worker transfers,
IndexedDB cursor walks, puts, key and value reads, font loading, srcset decode and iframe navigation.
Neither measures paint. The host timer includes automation and any polling.
RSS is a snapshot, not peak or private memory. It counts shared pages more
than once and compares a standalone RV8 renderer with a whole headless browser.
"""

import argparse
import filecmp
import json
import os
import shutil
import subprocess
import time
from contextlib import ExitStack, contextmanager
from functools import partial
from statistics import median

if __package__:
    from .compare_ladybird import ladybird
    from .compare_wide_blocks import wide_blocks
else:
    from compare_ladybird import ladybird
    from compare_wide_blocks import wide_blocks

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
    const elapsed = performance.now() - start;
    const children = root.childNodes;
    if (children.length !== n) throw Error('incorrect direct child count');
    for (let i = 0; i < n; ++i)
        if (children[i] !== rows[i]) throw Error('incorrect direct child at ' + i);
    return JSON.stringify([elapsed, rows.length, sum]);
})"""


def balanced_order(items, index):
    # A balanced Latin square and its reverse: twice per position and ordered pair.
    keys = list(items)
    offsets = [0, 1, -1, 2, -2]
    if len(keys) != len(offsets):
        raise ValueError('The ten-round schedule requires five entries')
    if index % 2:
        offsets.reverse()
    return [keys[(index + offset) % 5] for offset in offsets]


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
def rv8(binary, url=URL, *, env=None):
    with subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as proc:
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
            navigate = partial(request, 'Navigate')
            navigate(url)
            yield proc.pid, partial(request, 'Evaluate'), navigate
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
def reference(engine, url=URL, *, blood=None, channel=None, versions=None, viewport=(800, 600), **launch):
    # The page-only suite records versions instead of sampling process trees.
    measure_rss = versions is None
    before = {p for p, _, _ in process_snapshot()} if measure_rss else set()
    with engine.launch(headless=True, executable_path=blood, env={} if blood else None,
                       channel=channel, timeout=720000, **launch) as browser:
        page = browser.new_page(viewport={'width': viewport[0], 'height': viewport[1]})
        page.set_default_navigation_timeout(90000)
        page.goto(url)
        pid = None
        if measure_rss and (blood or engine.name == 'firefox'):
            # Blood speaks CDP but returns an empty SystemInfo process list.
            # The Playwright driver is our child; its new child is the browser.
            snapshot = process_snapshot()
            drivers = {p for p, parent, _ in snapshot if parent == os.getpid() and p in before}
            pid, = [p for p, parent, _ in snapshot if parent in drivers and p not in before]
        elif measure_rss and engine.name == 'chromium':
            session = browser.new_browser_cdp_session()
            processes = session.send('SystemInfo.getProcessInfo')['processInfo']
            pid = next(p['id'] for p in processes if p['type'] == 'browser')
            session.detach()
        # WebKit's macOS XPC processes are outside this tree, so omit its RSS.
        if not blood:
            print(engine.name, browser.version)
            if versions is not None:
                versions[engine.name] = browser.version
        yield pid, page.evaluate, page.goto


def batch(evaluate, count):
    script = f'{SCRIPT}({count})'
    start = time.perf_counter()
    result = evaluate(script)
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, rows, checksum = json.loads(result)
    if rows != count or checksum != count * (count - 1) // 2 or (count == ROWS and not page_ms > 0):
        raise RuntimeError(f'invalid batch: {result}')
    return page_ms, elapsed


def javascript_feed(evaluate, count=32768):
    script = '''(n => {
        const input = JSON.stringify(Array.from({length: n}, (_, id) =>
            ({id, title: `Café ${id} 🦊`, rank: id % 97, hidden: id % 5 === 0})));
        const start = performance.now();
        const parsed = JSON.parse(input);
        const items = parsed.filter(item => !item.hidden);
        items.sort((a, b) => b.rank - a.rank);
        const output = items.map(item => `${item.id}:${item.title}`).join('\\n');
        const elapsed = performance.now() - start;
        if (parsed.length !== n) throw Error('incorrect feed length');
        for (let i = 0; i < n; ++i) {
            const item = parsed[i];
            if (item.id !== i || item.rank !== i % 97 || item.hidden !== (i % 5 === 0) ||
                item.title !== `Café ${i} 🦊`) throw Error('incorrect feed input at ' + i);
        }
        return JSON.stringify([elapsed, output]);
    })''' + f'({count})'
    start = time.perf_counter()
    result = evaluate(script)
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, output = json.loads(result)
    check_javascript_feed(count, page_ms, output)
    return page_ms, elapsed


def check_javascript_feed(count, page_ms, output):
    visible = sorted((i for i in range(count) if i % 5), key=lambda i: -(i % 97))
    if output != '\n'.join(f'{i}:Café {i} 🦊' for i in visible) or (count == 32768 and not page_ms > 0):
        raise RuntimeError('incorrect JavaScript feed content, order or timing')


FEED_PHASES = ('parse', 'filter', 'sort', 'format')


def javascript_feed_phases(evaluate, warmup=False):
    if warmup:
        evaluate(r'''(() => {
            window.runFeed = n => {
                const input = JSON.stringify(Array.from({length: n}, (_, id) =>
                    ({id, title: `Café ${id} 🦊`, rank: id % 97, hidden: id % 5 === 0})));
                const start = performance.now();
                const records = JSON.parse(input);
                const parsed = performance.now();
                const items = records.filter(item => !item.hidden);
                const filtered = performance.now();
                items.sort((a, b) => b.rank - a.rank);
                const sorted = performance.now();
                const output = items.map(item => `${item.id}:${item.title}`).join('\n');
                const end = performance.now();
                return JSON.stringify([[parsed - start, filtered - parsed,
                    sorted - filtered, end - sorted], output]);
            };
        })()''')
    samples = []
    for _ in range(1 if warmup else 5):
        start = time.perf_counter()
        result = evaluate('window.runFeed(32768)')
        elapsed = (time.perf_counter() - start) * 1000
        phases, output = json.loads(result)
        if len(phases) != len(FEED_PHASES) or not all(0 <= t < float('inf') for t in phases):
            raise RuntimeError(f'invalid JavaScript feed phases: {phases}')
        check_javascript_feed(32768, sum(phases), output)
        samples.append((sum(phases), elapsed, *phases))
    return tuple(map(median, zip(*samples)))


ROW_PHASES = ('create', 'attributes', 'text', 'append', 'query', 'read and check')


def row_phases(evaluate, count=ROWS):
    # Group equal operations so the clock is read seven times, not once per DOM call.
    start = time.perf_counter()
    result = evaluate('''(n => {
        const root = document.querySelector('main'), nodes = new Array(n);
        const times = [performance.now()];
        for (let i = 0; i < n; ++i) nodes[i] = document.createElement('div');
        times.push(performance.now());
        for (let i = 0; i < n; ++i) nodes[i].setAttribute('data-index', String(i));
        times.push(performance.now());
        for (let i = 0; i < n; ++i) nodes[i].textContent = 'row ' + i;
        times.push(performance.now());
        for (const node of nodes) root.appendChild(node);
        times.push(performance.now());
        const rows = document.querySelectorAll('main div[data-index]');
        times.push(performance.now());
        let sum = 0;
        for (let i = 0; i < rows.length; ++i) {
            const value = rows[i].getAttribute('data-index');
            if (rows[i] !== nodes[i] || value !== String(i) || rows[i].textContent !== 'row ' + i)
                throw Error('incorrect row ' + i);
            sum += Number(value);
        }
        times.push(performance.now());
        return JSON.stringify([rows.length, sum, times]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    rows, checksum, times = json.loads(result)
    phases = [end - begin for begin, end in zip(times, times[1:])]
    if (rows != count or checksum != count * (count - 1) // 2 or
            len(phases) != len(ROW_PHASES) or min(phases) < 0 or (count == ROWS and not sum(phases) > 0)):
        raise RuntimeError(f'invalid row phases: {result}')
    return sum(phases), elapsed, *phases


def evaluations(evaluate, iterations=200):
    evaluate('window.evalCount = 0; window.evalStart = performance.now(); 0')
    start = time.perf_counter()
    for expected in range(1, iterations + 1):
        result = evaluate('String(++window.evalCount)')
        if result != str(expected):
            raise RuntimeError(f'evaluation {expected} returned {result!r}')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms = float(evaluate('performance.now() - window.evalStart'))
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


def list_search(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const rows = document.querySelectorAll('main div');
        const needle = document.querySelector('main').children[50];
        if (rows.length !== 500 || !needle) throw Error('missing rows');
        const search = () => Array.prototype.indexOf.call(rows, needle);
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < 25000; ++i) matches += search() === 50;
        Object.defineProperty(rows, 'length', {get() { return 10; }});
        for (let i = 0; i < 25000; ++i) matches += search() === -1;
        const elapsed = performance.now() - start;
        if (!(50 in rows) || rows[50] !== needle || 500 in rows) throw Error('incorrect bounds');
        return JSON.stringify([elapsed, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 50000 or not page_ms > 0:
        raise RuntimeError(f'invalid NodeList searches: {result}')
    return page_ms, elapsed


def list_properties(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const rows = document.querySelectorAll('main div');
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < 50000; ++i) {
            matches += rows['probe' + i] === undefined;
            matches += rows.length === 500;
        }
        return JSON.stringify([performance.now() - start, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 100000 or not page_ms > 0:
        raise RuntimeError(f'invalid NodeList property reads: {result}')
    return page_ms, elapsed


def child_growth(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('div');
        const list = root.childNodes;
        const nodes = Array.from({length: 4096}, (_, i) => i % 2
            ? document.createTextNode(String(i)) : document.createElement('i'));
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < nodes.length; ++i) {
            root.appendChild(nodes[i]);
            matches += list[i] === nodes[i] && list[i >> 1] === nodes[i >> 1] &&
                list[i + 1] === undefined && list.length === i + 1;
        }
        const elapsed = performance.now() - start;
        root.prepend(nodes[4000]);
        nodes[7].remove();
        if (list[0] !== nodes[4000] || list[7] !== nodes[6] || list[8] !== nodes[8] ||
            list.length !== 4095 || list[4094] !== nodes[4095]) throw Error('stale child list');
        return JSON.stringify([elapsed, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 4096 or not page_ms > 0:
        raise RuntimeError(f'invalid growing child list: {result}')
    return page_ms, elapsed


def collection_names(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('div');
        const rows = root.children;
        const keys = Array.from({length: 1024}, (_, i) => 'row' + i);
        const nodes = keys.map(key => {
            const node = document.createElement('span');
            node.id = key;
            return root.appendChild(node);
        });
        let matches = 0;
        const start = performance.now();
        for (let j = 0; j < 32768; ++j) {
            const i = (j * 73) & 1023;
            const renamed = j % 2048 < 1024;
            if (j % 1024 === 0) nodes[1023].id = renamed ? 'changed' : keys[1023];
            const missing = j % 4 === 0;
            const expected = missing || (i === 1023 && renamed) ? null : nodes[i];
            matches += rows.namedItem(missing ? 'absent' : keys[i]) === expected;
        }
        return JSON.stringify([performance.now() - start, matches, rows.length]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, length = json.loads(result)
    if matches != 32768 or length != 1024 or not page_ms > 0:
        raise RuntimeError(f'invalid live collection name lookups: {result}')
    return page_ms, elapsed


COLLECTION_KEYS = {
    'collection-keys-small': (8, 'unique', 8192),
    'collection-keys-unique': (3000, 'unique', 16),
    'collection-keys-mixed': (3000, 'mixed', 16),
    'collection-keys-plain': (3000, 'plain', 16),
}


def collection_keys(evaluate, count, mode, reads, warmup=False):
    if warmup:
        reads = 2
    script = '''((n, mode, reads) => {
        const root = document.createElement('div');
        const id = i => 'common-prefix-' + String(i).padStart(6, '0');
        for (let i = 0; i < n; ++i) {
            const svg = mode === 'mixed' && i % 3 === 1;
            const el = svg ? document.createElementNS('http://www.w3.org/2000/svg', 'svg') : document.createElement('i');
            if (mode !== 'plain') el.id = id(i);
            if (mode === 'mixed') el.setAttribute('name', i % 2 ? id(i + 1) : 'name-' + i);
            root.appendChild(el);
        }
        const items = root.children;
        let keys, total = 0;
        const start = performance.now();
        for (let i = 0; i < reads; ++i) {
            keys = Reflect.ownKeys(items);
            total += keys.length;
        }
        return JSON.stringify([performance.now() - start, total, keys]);
    })''' + f'({count}, "{mode}", {reads})'
    start = time.perf_counter()
    result = evaluate(script)
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, total, keys = json.loads(result)
    expected = list(map(str, range(count)))
    if mode != 'plain':
        names = {}
        for i in range(count):
            names[f'common-prefix-{i:06}'] = None
            if mode == 'mixed' and i % 3 != 1:
                names[f'common-prefix-{i+1:06}' if i % 2 else f'name-{i}'] = None
        expected.extend(names)
    if keys != expected or total != reads * len(expected) or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid {mode} HTMLCollection keys: {len(keys)} keys, {total} total, {page_ms} ms')
    return page_ms, elapsed


def token_reads(evaluate, warmup=False):
    count = 256 if warmup else 16384
    start = time.perf_counter()
    result = evaluate('''(count => {
        const node = document.createElement('div');
        const names = Array.from({length: 256}, (_, i) => 'token' + i);
        node.className = names.join(' ');
        const list = node.classList;
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const index = i % names.length;
            matches += list.length === names.length;
            matches += list.item(index) === names[index];
            matches += list.contains(i % 2 ? names[index] : 'missing') === Boolean(i % 2);
        }
        const ms = performance.now() - start;
        node.className = 'changed changed';
        if (list.length !== 1 || list.item(0) !== 'changed' || list.contains(names[0]))
            throw Error('stale token list');
        node.removeAttribute('class');
        if (list.length !== 0 || list.item(0) !== null || list.contains('changed'))
            throw Error('stale removed attribute');
        return JSON.stringify([ms, matches]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count * 3 or not page_ms >= 0:
        raise RuntimeError(f'invalid token reads: {result}')
    return page_ms, elapsed


def token_writes(evaluate, warmup=False):
    count = 4 if warmup else 96
    start = time.perf_counter()
    result = evaluate('''(count => {
        const base = Array.from({length: 1024}, (_, i) => 'a' + i);
        const extra = Array.from({length: 256}, (_, i) => 'b' + (255 - i));
        const add = [], remove = [];
        for (let i = 0; i < 128; ++i) {
            add.push(extra[2*i], base[1023-i], extra[2*i+1], extra[2*i]);
            remove.push(base[8*i], 'missing' + i, extra[2*i], base[8*i]);
        }
        const initial = base.join(' ');
        const added = base.concat(extra).join(' ');
        const kept = base.filter((_, i) => i % 8 !== 0).concat(extra.filter((_, i) => i % 2));
        const final = kept.join(' ');
        const nodes = Array.from({length: count}, () => {
            const node = document.createElement('div');
            node.className = initial;
            return node;
        });
        const lists = nodes.map(node => node.classList);
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            lists[i].add(...add);
            matches += nodes[i].getAttribute('class') === added;
            lists[i].remove(...remove);
            matches += nodes[i].getAttribute('class') === final;
        }
        const ms = performance.now() - start;
        const node = nodes[0], list = lists[0];
        const observer = new MutationObserver(() => {});
        observer.observe(node, {attributes: true, attributeOldValue: true});
        for (const [method, args, bad, error] of [['add', add, '', 'SyntaxError'],
                                                  ['remove', kept.slice(0, 512), 'x y', 'InvalidCharacterError']]) {
            let thrown;
            try { list[method](...args, bad); } catch (e) { thrown = e.name; }
            if (thrown !== error || observer.takeRecords().length || node.className !== final ||
                list.length !== kept.length || !kept.every((name, i) => list.item(i) === name))
                throw Error('non-atomic classList.' + method);
        }
        list.add(...kept.slice(0, 512));
        list.remove(...extra.filter((_, i) => i % 2 === 0));
        const records = observer.takeRecords();
        observer.disconnect();
        if (records.length !== 2 || records.some(r => r.attributeName !== 'class' || r.oldValue !== final) ||
            node.className !== final) throw Error('incorrect class mutation records');
        return JSON.stringify([ms, matches]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count * 2 or not 0 <= page_ms < float('inf') or (not warmup and page_ms == 0):
        raise RuntimeError(f'invalid token writes: {result}')
    return page_ms, elapsed


def token_noops(evaluate, warmup=False):
    count = 256 if warmup else 8192
    start = time.perf_counter()
    result = evaluate('''(count => {
        const node = document.createElement('div');
        const names = Array.from({length: 256}, (_, i) => 'token' + i);
        const raw = '  ' + names.join('  ') + ' token1 ';
        node.className = raw;
        const list = node.classList;
        const observer = new MutationObserver(() => {});
        observer.observe(node, {attributes: true});
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            matches += list.toggle(names[i % names.length], true) === true;
            matches += list.toggle('missing', false) === false;
            matches += list.replace('missing', 'other') === false;
        }
        const ms = performance.now() - start;
        if (observer.takeRecords().length || list.value !== raw)
            throw Error('unexpected write or normalization');
        if (!list.toggle('missing', true) || !list.replace('missing', 'other') ||
            list.toggle('other', false) || observer.takeRecords().length !== 3 ||
            list.value !== names.join(' ')) throw Error('missing update');
        observer.disconnect();
        return JSON.stringify([ms, matches]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count * 3 or not page_ms >= 0:
        raise RuntimeError(f'invalid token mutations: {result}')
    return page_ms, elapsed


def sparse_iterator(evaluate, warmup=False):
    cycles = 4 if warmup else 128
    start = time.perf_counter()
    result = evaluate('''(cycles => {
        const root = document.createElement('div'), hits = [];
        for (let i = 0; i < 8192; ++i) {
            const child = root.appendChild(document.createElement('i'));
            if (i % 256 === 128) hits.push(child.appendChild(document.createTextNode('x')));
        }
        const it = document.createNodeIterator(root, NodeFilter.SHOW_TEXT);
        if (it.referenceNode !== root || !it.pointerBeforeReferenceNode || it.previousNode() !== null)
            throw Error('incorrect initial iterator state');
        let found = 0, ends = 0;
        const start = performance.now();
        for (let pass = 0; pass < cycles; ++pass) {
            for (let j = 0; j < hits.length; ++j) found += it.nextNode() === hits[j];
            ends += it.nextNode() === null;
            for (let j = hits.length - 1; j >= 0; --j) found += it.previousNode() === hits[j];
            ends += it.previousNode() === null;
        }
        const ms = performance.now() - start;
        if (it.referenceNode !== hits[0] || !it.pointerBeforeReferenceNode)
            throw Error('incorrect final iterator state');
        return JSON.stringify([ms, found, ends]);
    })(''' + str(cycles) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, found, ends = json.loads(result)
    if (found, ends) != (64 * cycles, 2 * cycles) or not page_ms >= 0:
        raise RuntimeError(f'invalid sparse iterator traversal: {result}')
    return page_ms, elapsed


def collection_ends(evaluate, warmup=False, *, attributes=False):
    count = 32 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''((n, attributes) => {
        const root = document.createElement('div');
        const nodes = Array.from({length: n}, () => {
            const node = document.createElement('span');
            node.className = 'hit';
            return root.appendChild(node);
        });
        const other = root.appendChild(document.createElement('b'));
        const list = root.getElementsByClassName('hit');
        let matches = 0, lengths = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            if (attributes) other.setAttribute('data-noise', String(i));
            const j = attributes ? n - 1 : (i % 2 ? n - 1 - (i >> 1) : i >> 1);
            matches += list[j] === nodes[j];
            lengths += list.length === n;
        }
        const elapsed = performance.now() - start;
        if (attributes && other.getAttribute('data-noise') !== String(n - 1))
            throw Error('incorrect final data-noise value');
        let controls = 0;
        function check(expected) {
            if (list.length !== expected.length) throw Error('stale collection length');
            for (let i = 0; i < expected.length; ++i)
                if (list[i] !== expected[i] || list.item(i) !== expected[i])
                    throw Error('stale collection identity/order at ' + i);
            if (list.item(expected.length) !== null || list[expected.length] !== undefined ||
                expected.length in list || list.item(-1) !== null || list[-1] !== undefined)
                throw Error('incorrect collection bounds');
            ++controls;
        }
        check(nodes);
        root.prepend(nodes[n - 1]);
        check([nodes[n - 1], ...nodes.slice(0, n - 1)]);
        nodes[1].remove();
        const retained = [nodes[n - 1], nodes[0], ...nodes.slice(2, n - 1)];
        check(retained);
        nodes[0].className = 'miss';
        check(retained.filter(node => node !== nodes[0]));
        nodes[0].className = 'hit';
        check(retained);
        nodes[0].id = 'renamed';
        if (list.namedItem('renamed') !== nodes[0]) throw Error('stale collection name');
        nodes[0].id = 'changed';
        if (list.namedItem('renamed') !== null || list.namedItem('changed') !== nodes[0])
            throw Error('stale renamed collection name');
        return JSON.stringify([elapsed, matches, lengths, controls]);
    })(''' + f'{count}, {json.dumps(attributes)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [count, count, 5] or not page_ms >= 0:
        mode = 'collection-attributes' if attributes else 'collection-ends'
        raise RuntimeError(f'invalid {mode} reads: {result}')
    return page_ms, elapsed


def selected_index(evaluate, warmup=False):
    n, rounds = (32, 8) if warmup else (1024, 256)
    start = time.perf_counter()
    result = evaluate('''((n, rounds) => {
        const select = document.createElement('select');
        select.multiple = true;
        const group = select.appendChild(document.createElement('optgroup'));
        const options = Array.from({length: n}, (_, i) =>
            (i < n / 2 ? group : select).appendChild(document.createElement('option')));
        const head = options[0], tail = options[n - 1];
        let hits = 0;
        function read(expected, count) {
            for (let i = 0; i < count; ++i) hits += select.selectedIndex === expected;
        }
        function steady(expected) {
            read(expected, 1);
            const start = performance.now();
            read(expected, rounds * 16);
            return performance.now() - start;
        }
        const start = performance.now();
        for (let i = 0; i < rounds; ++i) {
            if (i % 2) select.selectedIndex = -1;
            else tail.selected = true;
            read(i % 2 ? -1 : n - 1, 16);
        }
        const mixed = performance.now() - start;
        const empty = steady(-1);
        tail.selected = true;
        const last = steady(n - 1);
        head.selected = true;
        const first = steady(0);
        const live = select.selectedOptions;
        function check(index, ...expected) {
            if (select.selectedIndex !== index || select.length !== n ||
                live !== select.selectedOptions || live.length !== expected.length ||
                expected.some((option, i) => live[i] !== option || live.item(i) !== option))
                throw Error('incorrect selection identity or order at ' + index);
        }
        check(0, head, tail);
        select.insertBefore(tail, group);
        check(0, tail, head);
        tail.selected = false;
        check(1, head);
        select.appendChild(tail);
        check(0, head);
        select.selectedIndex = -1;
        check(-1);
        return JSON.stringify([hits, mixed, last, empty, first]);
    })(''' + f'{n}, {rounds})')
    elapsed = (time.perf_counter() - start) * 1000
    hits, *phases = json.loads(result)
    if hits != rounds * 64 + 3 or len(phases) != 4 or not all(t >= 0 for t in phases):
        raise RuntimeError(f'invalid selectedIndex reads: {result}')
    return sum(phases), elapsed, *phases


def radio_selection(evaluate, warmup=False):
    count = 24 if warmup else 480
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        host.innerHTML = '<span></span>'.repeat(128) + '<input type=radio required name=q>'.repeat(12);
        const radios = host.querySelectorAll('input');
        const validity = radios[0].validity;
        if (!validity.valueMissing) throw Error('empty required group is valid');
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const index = i % 12;
            radios[index].checked = true;
            matches += radios[index].checked && !radios[(index + 11) % 12].checked && !validity.valueMissing;
        }
        const elapsed = performance.now() - start;
        radios[11].checked = false;
        if (!validity.valueMissing || host.querySelector(':checked')) throw Error('stale selection');
        host.remove();
        return JSON.stringify([elapsed, matches]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count or not page_ms >= 0:
        raise RuntimeError(f'invalid radio selection: {result}')
    return page_ms, elapsed


def meter_updates(evaluate, warmup=False, *, clamped=False):
    count = 256 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''((count, clamped) => {
        const meter = document.body.appendChild(document.createElement('meter'));
        meter.max = 100;
        meter.low = 25;
        meter.high = 75;
        meter.optimum = 90;
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const n = i % 101;
            meter.value = clamped ? n + 101 : n;
            matches += meter.value === (clamped ? 100 : n);
        }
        const elapsed = performance.now() - start;
        const raw = meter.getAttribute('value');
        meter.max = 250;
        const expanded = meter.value;
        meter.remove();
        return JSON.stringify([elapsed, matches, raw, expanded]);
    })(''' + f'{count}, {json.dumps(clamped)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, raw, expanded = json.loads(result)
    last = (count - 1) % 101 + (101 if clamped else 0)
    if matches != count or raw != str(last) or expanded != last or not page_ms >= 0:
        raise RuntimeError(f'invalid meter update: {result}')
    return page_ms, elapsed


def table_edits(evaluate, warmup=False):
    size = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''(n => {
        const table = document.createElement('table');
        const body = table.createTBody();
        const rows = table.rows;
        for (let i = 0; i < n; ++i)
            body.insertRow().insertCell().textContent = 'entry ' + i;

        function check(first, removed) {
            if (removed.some(row => row.parentNode !== null)) throw Error('deleted row still attached');
            let count = 0;
            for (let row = body.firstChild; row; row = row.nextSibling) {
                const cell = row.firstChild;
                if (rows[count] !== row || row.localName !== 'tr' || !cell || cell.localName !== 'td' ||
                    cell.nextSibling || cell.textContent !== 'entry ' + (first + count))
                    throw Error('incorrect table entry at ' + count);
                ++count;
            }
            return [rows.length, count];
        }

        const head = Array.from(rows).slice(0, n / 2);
        let start = performance.now();
        for (let i = 0; i < n / 2; ++i) {
            table.deleteRow(0);
            table.insertRow().insertCell().textContent = 'entry ' + (n + i);
        }
        let elapsed = performance.now() - start;
        const forward = check(n / 2, head);
        const tail = Array.from(rows).slice(-n / 4);
        start = performance.now();
        for (let i = n / 2 - 1; i >= n / 4; --i) {
            table.deleteRow(-1);
            table.insertRow(0).insertCell().textContent = 'entry ' + i;
        }
        elapsed += performance.now() - start;
        return JSON.stringify([elapsed, forward, check(n / 4, tail)]);
    })(''' + str(size) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, forward, backward = json.loads(result)
    if forward != [size, size] or backward != [size, size] or not page_ms >= 0:
        raise RuntimeError(f'invalid table edits: {result}')
    return page_ms, elapsed


def table_section_rows(evaluate, warmup=False, *, retained=False):
    count, iterations = (32, 128) if warmup else (128, 512)
    start = time.perf_counter()
    result = evaluate('''((n, iterations, retained) => {
        const body = document.createElement('tbody');
        const expected = Array.from({length: n}, () => {
            const row = body.appendChild(document.createElement('tr'));
            for (let i = 0; i < 2; ++i) {
                const cell = row.appendChild(document.createElement('td'));
                for (let j = 0; j < 2; ++j)
                    cell.appendChild(document.createElement('span'));
            }
            return row;
        });
        const list = body.rows;
        let matches = 0;
        const start = performance.now();
        if (retained) {
            for (let i = 0; i < iterations; ++i) {
                matches += list.length === n;
                matches += list.item(n - 1) === expected[n - 1];
            }
        } else {
            for (let i = 0; i < iterations; ++i) {
                matches += body.rows.length === n;
                matches += body.rows.item(n - 1) === expected[n - 1];
            }
        }
        const elapsed = performance.now() - start;
        let controls = 0;
        function check(list, expected) {
            if (list.length !== expected.length) throw Error('stale section rows length');
            for (let i = 0; i < expected.length; ++i)
                if (list[i] !== expected[i] || list.item(i) !== expected[i])
                    throw Error('stale section row identity/order at ' + i);
            if (list.item(expected.length) !== null || list[expected.length] !== undefined ||
                expected.length in list || list.item(-1) !== null || list[-1] !== undefined)
                throw Error('incorrect section rows bounds');
            ++controls;
        }
        check(list, expected);
        const extra = body.appendChild(document.createElement('tr'));
        expected.push(extra);
        check(list, expected);
        extra.remove();
        expected.pop();
        check(list, expected);
        const replacement = document.createElement('tr');
        body.replaceChild(replacement, expected[1]);
        expected[1] = replacement;
        check(list, expected);
        body.insertBefore(expected[n - 1], expected[0]);
        expected.unshift(expected.pop());
        check(list, expected);
        const other = document.createElement('tbody'), otherList = other.rows;
        const moved = expected.shift();
        other.appendChild(moved);
        check(list, expected);
        check(otherList, [moved]);
        body.appendChild(moved);
        expected.push(moved);
        check(list, expected);
        check(otherList, []);
        const nested = expected[0].appendChild(document.createElement('td'))
            .appendChild(document.createElement('table'))
            .appendChild(document.createElement('tbody'));
        nested.appendChild(document.createElement('tr'));
        check(list, expected);
        body.appendChild(document.createElementNS('urn:rv8:table-section-rows', 'tr'));
        check(list, expected);
        const firstTable = document.createElement('table');
        firstTable.appendChild(body);
        check(list, expected);
        body.remove();
        check(list, expected);
        document.createElement('table').appendChild(body);
        check(list, expected);
        document.implementation.createHTMLDocument('').adoptNode(body);
        check(list, expected);
        const inserted = body.insertRow(1);
        expected.splice(1, 0, inserted);
        check(list, expected);
        body.deleteRow(1);
        expected.splice(1, 1);
        check(list, expected);
        function named(key, expected) {
            for (let i = 0; i < 2; ++i)
                if (list.namedItem(key) !== expected) throw Error('stale section row name: ' + key);
        }
        const row = expected[0];
        row.id = 'row-id';
        row.setAttribute('name', 'row-name');
        named('row-id', row);
        named('row-name', row);
        row.id = 'changed-id';
        row.setAttribute('name', 'changed-name');
        named('row-id', null);
        named('row-name', null);
        named('changed-id', row);
        named('changed-name', row);
        row.removeAttribute('id');
        row.removeAttribute('name');
        named('changed-id', null);
        named('changed-name', null);
        return JSON.stringify([elapsed, matches, controls]);
    })(''' + f'{count}, {iterations}, {json.dumps(retained)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, controls = json.loads(result)
    if matches != iterations * 2 or controls != 17 or not page_ms >= 0:
        raise RuntimeError(f'invalid table section rows reads: {result}')
    return page_ms, elapsed


def cell_index(evaluate, warmup=False):
    width, passes = (64, 2) if warmup else (1024, 8)
    start = time.perf_counter()
    result = evaluate('''((width, passes) => {
        const row = document.createElement('tr');
        const cells = [];
        for (let i = 0; i < width; ++i)
            cells.push(row.appendChild(document.createElement(i % 2 ? 'td' : 'th')));
        let matches = 0;
        const start = performance.now();
        for (let p = 0; p < passes; ++p) {
            for (let i = 0; i < width; ++i) matches += cells[i].cellIndex === i;
            for (let i = width - 1; i >= 0; --i) matches += cells[i].cellIndex === i;
        }
        const elapsed = performance.now() - start;
        const head = cells[0], tail = cells[width - 1];
        row.insertBefore(tail, head);
        const indices = [head.cellIndex, tail.cellIndex];
        tail.colSpan = 3;
        indices.push(tail.colSpan, head.cellIndex);
        row.insertBefore(document.createElement('span'), head);
        indices.push(head.cellIndex, cells[1].cellIndex);
        const other = document.createElement('tr');
        other.appendChild(head);
        indices.push(cells[1].cellIndex, head.cellIndex);
        head.remove();
        indices.push(head.cellIndex);
        return JSON.stringify([elapsed, matches, indices]);
    })(''' + f'{width}, {passes})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, indices = json.loads(result)
    if matches != 2 * width * passes or indices != [1, 0, 3, 1, 1, 2, 1, 0, -1] or not page_ms >= 0:
        raise RuntimeError(f'invalid cellIndex walk: {result}')
    return page_ms, elapsed


def option_index(evaluate, warmup=False):
    width, passes = (64, 2) if warmup else (1024, 8)
    start = time.perf_counter()
    result = evaluate('''((width, passes) => {
        const select = document.createElement('select');
        const options = [];
        let parent = select;
        for (let i = 0; i < width; ++i) {
            if (i % 32 === 0) parent = select;
            if (i % 32 === 16) parent = select.appendChild(document.createElement('optgroup'));
            options.push(parent.appendChild(document.createElement('option')));
        }
        let matches = 0;
        const start = performance.now();
        for (let p = 0; p < passes; ++p) {
            for (let i = 0; i < width; ++i) matches += options[i].index === i;
            for (let i = width - 1; i >= 0; --i) matches += options[i].index === i;
        }
        const elapsed = performance.now() - start;
        const head = options[0], firstGrouped = options[16], tail = options[width - 1];
        const indices = [firstGrouped.index, firstGrouped.index];
        select.insertBefore(tail, head);
        indices.push(tail.index, head.index, firstGrouped.index);
        firstGrouped.parentNode.insertBefore(head, firstGrouped);
        indices.push(options[1].index, head.index, firstGrouped.index);
        const other = document.createElement('select');
        other.appendChild(document.createElement('option'));
        other.appendChild(head);
        indices.push(head.index, firstGrouped.index, firstGrouped.index);
        head.remove();
        indices.push(head.index);
        return JSON.stringify([elapsed, matches, indices]);
    })(''' + f'{width}, {passes})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, indices = json.loads(result)
    if matches != 2 * width * passes or indices != [16, 16, 0, 1, 17, 1, 16, 17, 1, 16, 16, 0] or not page_ms >= 0:
        raise RuntimeError(f'invalid option index walk: {result}')
    return page_ms, elapsed


def matrix_dictionary(evaluate, warmup=False):
    count = 128 if warmup else 16384
    start = time.perf_counter()
    result = evaluate('''(count => {
        const matrix = new DOMMatrix();
        let reads = 0;
        const step = Object.create({get e() { return ++reads; }});
        step.f = -2;
        const start = performance.now();
        for (let i = 0; i < count; ++i) matrix.multiplySelf(step);
        return JSON.stringify([performance.now() - start, reads, matrix.e, matrix.f, matrix.is2D]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, reads, x, y, is_2d = json.loads(result)
    if (reads, x, y, is_2d) != (count, count * (count + 1) // 2, -2 * count, True) or not page_ms >= 0:
        raise RuntimeError(f'invalid DOMMatrix dictionary conversion: {result}')
    return page_ms, elapsed


def slot_flatten(evaluate, warmup=False, *, width=4, reads=8192):
    if warmup:
        reads = min(64, reads // 8)
    start = time.perf_counter()
    result = evaluate('''((reads, width) => {
        let controls = 0;
        function check(slot, expected, flatten = true) {
            const actual = slot.assignedNodes({flatten});
            if (actual.length !== expected.length) throw Error('wrong flatten length');
            for (let i = 0; i < expected.length; ++i)
                if (actual[i] !== expected[i]) throw Error('wrong flatten identity/order at ' + i);
            const elements = slot.assignedElements({flatten});
            const filtered = expected.filter(node => node.nodeType === 1);
            if (elements.length !== filtered.length || elements.some((node, i) => node !== filtered[i]))
                throw Error('wrong assigned element identity/order');
            ++controls;
        }
        for (const mode of ['named', 'manual']) {
            const host = document.querySelector('main').appendChild(document.createElement('div'));
            host.hidden = true;
            try {
                const root = host.attachShadow({mode: 'open', slotAssignment: mode});
                const outer = root.appendChild(document.createElement('slot'));
                outer.name = 'outer';
                const before = outer.appendChild(document.createTextNode('before'));
                const inner = outer.appendChild(document.createElement('slot'));
                inner.name = 'inner';
                const text = inner.appendChild(document.createTextNode('fallback'));
                inner.appendChild(document.createComment('ignored'));
                const element = inner.appendChild(document.createElement('b'));
                const after = outer.appendChild(document.createTextNode('after'));
                const a = host.appendChild(document.createElement('i'));
                const b = host.appendChild(document.createElement('i'));
                check(outer, [before, text, element, after]);
                check(outer, [], false);
                if (mode === 'manual') inner.assign(a, b);
                else { a.slot = 'inner'; b.slot = 'inner'; }
                check(outer, [before, a, b, after]);
                check(inner, [a, b], false);
                if (mode === 'manual') inner.assign(b, a);
                else host.prepend(b);
                check(outer, [before, b, a, after]);
                if (mode === 'manual') outer.assign(a);
                else a.slot = 'outer';
                check(outer, [a]);
                check(inner, [b]);
                if (a.assignedSlot !== outer || b.assignedSlot !== inner)
                    throw Error('wrong assignedSlot after transfer');
                if (mode === 'manual') { outer.assign(); inner.assign(); }
                else { a.slot = 'unused'; b.slot = 'unused'; }
                check(outer, [before, text, element, after]);
                const extra = inner.appendChild(document.createTextNode('extra'));
                check(outer, [before, text, element, extra, after]);
                text.remove();
                check(outer, [before, element, extra, after]);
                if (a.assignedSlot !== null || b.assignedSlot !== null)
                    throw Error('stale assignment after clear');
            } finally { host.remove(); }
        }
        const host = document.querySelector('main').appendChild(document.createElement('div'));
        host.hidden = true;
        try {
            const root = host.attachShadow({mode: 'open'});
            const slot = root.appendChild(document.createElement('slot'));
            slot.name = 'selected';
            const unrelatedSlot = root.appendChild(document.createElement('slot'));
            unrelatedSlot.name = 'unrelated';
            const unrelated = Array.from({length: 512}, () => {
                const child = host.appendChild(document.createElement('span'));
                child.slot = 'unrelated';
                return child;
            });
            const nodes = Array.from({length: width}, () => {
                const child = host.appendChild(document.createElement('i'));
                child.slot = 'selected';
                return child;
            });
            check(slot, nodes);
            check(unrelatedSlot, unrelated, false);
            let matches = 0;
            const start = performance.now();
            for (let i = 0; i < reads; ++i) {
                const actual = slot.assignedNodes({flatten: true});
                if (actual.length !== width) throw Error('incorrect length at ' + i);
                for (let j = 0; j < width; ++j)
                    if (actual[j] !== nodes[j]) throw Error('incorrect timed flatten at ' + i);
                ++matches;
            }
            const elapsed = performance.now() - start;
            nodes[1].slot = 'unrelated';
            check(slot, [nodes[0], ...nodes.slice(2)]);
            check(unrelatedSlot, unrelated.concat(nodes[1]), false);
            nodes[1].slot = 'selected';
            host.prepend(nodes[width - 1]);
            check(slot, [nodes[width - 1], ...nodes.slice(0, -1)]);
            if (host.childNodes.length !== 512 + width) throw Error('wrong host size');
            return JSON.stringify([elapsed, matches, controls, unrelated.length]);
        } finally { host.remove(); }
    })(''' + f'{reads}, {width})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [reads, 25, 512] or not page_ms >= 0:
        raise RuntimeError(f'invalid flattened slot reads: {result}')
    return page_ms, elapsed


def manual_slots(evaluate, warmup=False):
    cycles = 8 if warmup else 1024
    start = time.perf_counter()
    result = evaluate('''(cycles => {
        const host = document.createElement('div');
        host.hidden = true;
        document.querySelector('main').appendChild(host);
        try {
            const shadow = host.attachShadow({mode: 'open', slotAssignment: 'manual'});
            const first = shadow.appendChild(document.createElement('slot'));
            const second = shadow.appendChild(document.createElement('slot'));
            const nodes = [document.createElement('span'), document.createTextNode('b'),
                document.createElement('span'), document.createTextNode('d')];
            for (const node of nodes) host.appendChild(node);
            const unrelated = [];
            for (let i = 0; i < 512; ++i) {
                const slot = shadow.appendChild(document.createElement('slot'));
                const node = host.appendChild(document.createElement('span'));
                unrelated.push([slot, node]);
            }
            for (const [slot, node] of unrelated) slot.assign(node);
            const [a, b, c, d] = nodes;
            const start = performance.now();
            for (let i = 0; i < cycles; ++i) {
                first.assign(a, b, c, d);
                second.assign(d, b, a, c);
                first.assign(b, a, d, c);
                second.assign(c, d, a, b);
            }
            const elapsed = performance.now() - start;
            let assigned = 0;
            function check(slot, expected) {
                const actual = slot.assignedNodes();
                if (actual.length !== expected.length) throw Error('wrong assigned count');
                for (let i = 0; i < expected.length; ++i)
                    if (actual[i] !== expected[i] || expected[i].assignedSlot !== slot)
                        throw Error('wrong assignment identity or order at ' + i);
                assigned += actual.length;
            }
            check(first, []);
            check(second, [c, d, a, b]);
            for (const [slot, node] of unrelated) check(slot, [node]);
            return JSON.stringify([elapsed, cycles * 4, shadow.childNodes.length,
                host.childNodes.length, assigned, unrelated.length]);
        } finally {
            host.remove();
        }
    })(''' + str(cycles) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [cycles * 4, 514, 516, 516, 512] or not page_ms >= 0 or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid manual slot reassignment: {result}')
    return page_ms, elapsed


def slot_append(evaluate, warmup=False, *, late=False):
    count = 32 if warmup else 512
    start = time.perf_counter()
    result = evaluate('''((count, late) => {
        const host = document.createElement('div');
        document.querySelector('main').appendChild(host);
        try {
            const root = host.attachShadow({mode: 'open'});
            const fallback = root.appendChild(document.createElement('slot'));
            if (late) fallback.name = 'other';
            const named = root.appendChild(document.createElement('slot'));
            named.name = 'items';
            const duplicate = root.appendChild(document.createElement('slot'));
            duplicate.name = 'items';
            const nodes = Array.from({length: count}, (_, i) => {
                if (!late && i % 4 === 0) return document.createTextNode('text');
                const node = document.createElement('span');
                if (!late && i % 2) node.slot = 'items';
                return node;
            });
            let matches = 0;
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                host.appendChild(nodes[i]);
                if (late) nodes[i].slot = i % 2 ? 'items' : 'other';
                if (nodes[i].assignedSlot === (i % 2 ? named : fallback)) ++matches;
            }
            const elapsed = performance.now() - start;
            const lists = [fallback.assignedNodes(), named.assignedNodes()];
            const children = host.childNodes;
            for (let i = 0; i < count; ++i) {
                if (children[i] !== nodes[i] || nodes[i].parentNode !== host ||
                    lists[i % 2][i >> 1] !== nodes[i] ||
                    nodes[i].assignedSlot !== (i % 2 ? named : fallback))
                    throw Error('wrong light child or assignment at ' + i);
            }
            return JSON.stringify([elapsed, matches, children.length, lists[0].length,
                lists[1].length, duplicate.assignedNodes().length]);
        } finally {
            host.remove();
        }
    })(''' + f'{count}, {json.dumps(late)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [count, count, count // 2, count // 2, 0] or not page_ms >= 0:
        raise RuntimeError(f'invalid light child appends: {result}')
    return page_ms, elapsed


def slot_pop(evaluate, warmup=False):
    count = 32 if warmup else 512
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.querySelector('main').appendChild(document.createElement('div'));
        try {
            const root = host.attachShadow({mode: 'open'});
            const plain = root.appendChild(document.createElement('slot'));
            const fallback = plain.appendChild(document.createTextNode('fallback'));
            const named = root.appendChild(document.createElement('slot'));
            named.name = 'items';
            const duplicate = root.appendChild(document.createElement('slot'));
            duplicate.name = 'items';
            const nodes = Array.from({length: count}, (_, i) => {
                const node = i % 4 ? document.createElement('span') : document.createTextNode('x');
                if (i % 2) node.slot = 'items';
                return host.appendChild(node);
            });
            function check(slot, expected) {
                const list = slot.assignedNodes();
                if (list.length !== expected.length || expected.some((node, i) =>
                    list[i] !== node || node.assignedSlot !== slot || node.parentNode !== host))
                    throw Error('incorrect assignment: ' + slot.name);
            }
            check(plain, nodes.filter((_, i) => !(i % 2)));
            check(named, nodes.filter((_, i) => i % 2));
            check(duplicate, []);
            const remaining = nodes.slice(), order = [];
            for (let i = 0; i < count; ++i) {
                const index = [0, remaining.length >> 1, remaining.length - 1][i % 3];
                order.push(remaining.splice(index, 1)[0]);
            }
            let cleared = 0;
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                host.removeChild(order[i]);
                if (order[i].assignedSlot === null) ++cleared;
            }
            const elapsed = performance.now() - start;
            check(plain, []);
            check(named, []);
            check(duplicate, []);
            const flat = plain.assignedNodes({flatten: true});
            if (host.firstChild || flat.length !== 1 || flat[0] !== fallback)
                throw Error('missing fallback after removal');
            const [a, b, c, d, e] = nodes;
            for (const node of [a, b, c, d, e]) host.appendChild(node);
            host.removeChild(c);
            check(plain, [a, e]);
            check(named, [b, d]);
            c.slot = 'items';
            host.insertBefore(c, d);
            check(named, [b, c, d]);
            named.remove();
            check(duplicate, [b, c, d]);
            check(named, []);
            return JSON.stringify([elapsed, cleared]);
        } finally {
            host.remove();
        }
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, cleared = json.loads(result)
    if cleared != count or not page_ms >= 0:
        raise RuntimeError(f'invalid light child removals: {result}')
    return page_ms, elapsed


def shadow_insert(evaluate, warmup=False):
    insertions = 8 if warmup else 256
    start = time.perf_counter()
    result = evaluate('''(insertions => {
        const host = document.createElement('div');
        document.querySelector('main').appendChild(host);
        try {
            const shadow = host.attachShadow({mode: 'open'});
            const internal = Array.from({length: 512}, () =>
                shadow.appendChild(document.createElement('div')));
            const slots = Array.from({length: 16}, (_, i) => {
                const slot = document.createElement('slot');
                slot.name = 'slot-' + i;
                return shadow.appendChild(slot);
            });
            const light = Array.from({length: 128}, (_, i) => {
                const node = document.createElement('span');
                node.slot = 'slot-' + (i % slots.length);
                return host.appendChild(node);
            });
            function checkAssignments() {
                let assigned = 0;
                for (let i = 0; i < slots.length; ++i) {
                    const actual = slots[i].assignedNodes();
                    if (actual.length !== 8) throw Error('wrong assigned count at slot ' + i);
                    for (let j = 0; j < actual.length; ++j) {
                        const expected = light[i + j * slots.length];
                        if (actual[j] !== expected || expected.assignedSlot !== slots[i])
                            throw Error('wrong assignment identity or order at slot ' + i);
                    }
                    assigned += actual.length;
                }
                return assigned;
            }
            checkAssignments();
            const nodes = Array.from({length: insertions}, () => document.createElement('span'));
            const container = internal[0];
            const start = performance.now();
            for (const node of nodes) container.appendChild(node);
            const elapsed = performance.now() - start;
            const inserted = container.childNodes;
            if (inserted.length !== insertions) throw Error('wrong inserted count');
            for (let i = 0; i < nodes.length; ++i)
                if (inserted[i] !== nodes[i] || nodes[i].parentNode !== container ||
                    nodes[i].assignedSlot !== null)
                    throw Error('wrong inserted identity, order or parent at ' + i);
            for (let i = 0; i < internal.length; ++i)
                if (shadow.childNodes[i] !== internal[i]) throw Error('changed internal identity or order');
            for (let i = 0; i < slots.length; ++i)
                if (shadow.childNodes[internal.length + i] !== slots[i]) throw Error('changed slot identity or order');
            for (let i = 0; i < light.length; ++i)
                if (host.childNodes[i] !== light[i]) throw Error('changed light child identity or order');
            return JSON.stringify([elapsed, inserted.length, shadow.childNodes.length,
                host.childNodes.length, checkAssignments()]);
        } finally {
            host.remove();
        }
    })(''' + str(insertions) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    # Some reference browsers round the whole insertion loop to one clock tick or less.
    if checks != [insertions, 528, 128, 128] or not page_ms >= 0:
        raise RuntimeError(f'invalid shadow insertion: {result}')
    return page_ms, elapsed


def slot_removal(evaluate, warmup=False):
    removals = 8 if warmup else 128
    unrelated_count = 128
    start = time.perf_counter()
    result = evaluate('''((removals, unrelatedCount) => {
        const host = document.querySelector('main').appendChild(document.createElement('div'));
        try {
            const root = host.attachShadow({mode: 'open'});
            const groups = [];
            const unrelated = [];
            function makeSlot(name) {
                const slot = document.createElement('slot');
                if (name !== '') slot.name = name;
                return root.appendChild(slot);
            }
            function makeChildren(name) {
                const first = name === '' ? document.createTextNode('default text')
                    : document.createElement('span');
                const second = document.createElement('b');
                if (name !== '') {
                    first.slot = name;
                    second.slot = name;
                }
                host.appendChild(first);
                host.appendChild(second);
                return [first, second];
            }
            for (let i = 0; i < removals; ++i) {
                const name = i === 0 ? '' : 'transfer-' + i;
                groups.push([makeSlot(name), makeSlot(name), name]);
            }
            for (let i = 0; i < unrelatedCount; ++i) {
                const name = 'unrelated-' + i;
                unrelated.push([makeSlot(name), name]);
            }
            for (const group of groups) group[2] = makeChildren(group[2]);
            for (const group of unrelated) group[1] = makeChildren(group[1]);
            const unmatched = document.createElement('i');
            unmatched.slot = 'no-matching-slot';
            host.appendChild(unmatched);
            const comment = host.appendChild(document.createComment('not slottable'));
            const light = Array.from(host.childNodes);
            const beforeSlots = Array.from(root.childNodes);
            const removing = groups.map(group => group[0]);
            const remaining = groups.map(group => group[1]).concat(unrelated.map(group => group[0]));
            function check(slot, expected) {
                const actual = slot.assignedNodes();
                if (actual.length !== expected.length) throw Error('wrong assigned count');
                for (let i = 0; i < expected.length; ++i)
                    if (actual[i] !== expected[i] || expected[i].assignedSlot !== slot)
                        throw Error('wrong assignment identity, order or backpointer at ' + i);
                return actual.length;
            }
            function checkAssignments(removed) {
                let assigned = 0;
                for (const [first, successor, nodes] of groups) {
                    assigned += check(first, removed ? [] : nodes);
                    assigned += check(successor, removed ? nodes : []);
                    if (first.parentNode !== (removed ? null : root) ||
                        successor.parentNode !== root || first.childNodes.length !== 0 ||
                        successor.childNodes.length !== 0)
                        throw Error('wrong transfer slot parent or non-leaf slot');
                }
                for (const [slot, nodes] of unrelated) {
                    assigned += check(slot, nodes);
                    if (slot.parentNode !== root || slot.childNodes.length !== 0)
                        throw Error('changed unrelated slot parent or children');
                }
                if (unmatched.assignedSlot !== null || comment.assignedSlot !== undefined)
                    throw Error('assigned an unmatched element or a comment');
                if (host.childNodes.length !== light.length) throw Error('changed host child count');
                for (let i = 0; i < light.length; ++i)
                    if (host.childNodes[i] !== light[i] || light[i].parentNode !== host)
                        throw Error('changed host child identity, order or parent');
                const expectedSlots = removed ? remaining : beforeSlots;
                if (root.childNodes.length !== expectedSlots.length) throw Error('wrong slot count');
                for (let i = 0; i < expectedSlots.length; ++i)
                    if (root.childNodes[i] !== expectedSlots[i]) throw Error('changed slot order');
                return assigned;
            }
            const beforeAssigned = checkAssignments(false);
            const start = performance.now();
            for (const [slot, successor, nodes] of groups) {
                slot.remove();
                if (nodes[0].assignedSlot !== successor) throw Error('stale assignment after removal');
            }
            const elapsed = performance.now() - start;
            const afterAssigned = checkAssignments(true);
            return JSON.stringify([elapsed, removing.length, root.childNodes.length,
                host.childNodes.length, beforeAssigned, afterAssigned, unrelated.length]);
        } finally {
            host.remove();
        }
    })(''' + str(removals) + ', ' + str(unrelated_count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    assigned = (removals + unrelated_count) * 2
    if checks != [removals, removals + unrelated_count, assigned + 2,
                  assigned, assigned, unrelated_count] or not 0 <= page_ms < float('inf'):
        raise RuntimeError(f'invalid leaf slot removal: {result}')
    return page_ms, elapsed


def slot_renames(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const host = document.querySelector('main').appendChild(document.createElement('div'));
        const root = host.attachShadow({mode: 'open'});
        const moving = root.appendChild(document.createElement('slot'));
        const slots = Array.from({length: 4}, (_, i) => {
            const slot = document.createElement('slot');
            slot.name = 'group-' + i;
            return root.appendChild(slot);
        });
        const children = Array.from({length: 64}, (_, i) => {
            const child = document.createElement('b');
            child.slot = 'group-' + (i % 4);
            return host.appendChild(child);
        });
        const start = performance.now();
        let transfers = 0;
        for (let i = 0; i < 4096; ++i) {
            const group = i % 4;
            moving.name = 'group-' + group;
            if (children[group].assignedSlot === moving) ++transfers;
            moving.name = 'unused-' + i;
            if (children[group].assignedSlot === slots[group]) ++transfers;
        }
        const elapsed = performance.now() - start;
        for (let i = 0; i < slots.length; ++i) {
            const assigned = slots[i].assignedNodes();
            if (assigned.length !== 16) throw Error('wrong slot size');
            for (let j = 0; j < assigned.length; ++j)
                if (assigned[j] !== children[i + 4 * j] || assigned[j].assignedSlot !== slots[i])
                    throw Error('wrong assignment after renaming');
        }
        return JSON.stringify([elapsed, transfers, moving.name, moving.assignedNodes().length]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [8192, 'unused-4095', 0] or not page_ms > 0:
        raise RuntimeError(f'invalid slot rename: {result}')
    return page_ms, elapsed


def registry_upgrades(evaluate):
    evaluate('''(() => {
        document.body.innerHTML = '<div></div>'.repeat(8192) + '<x-late-511></x-late-511>';
        return true;
    })()''')
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.body;
        const candidate = root.lastElementChild;
        let upgrades = 0;
        const start = performance.now();
        for (let i = 0; i < 1024; ++i) {
            customElements.define('x-late-' + i, class extends HTMLElement {
                constructor() { super(); ++upgrades; }
            });
        }
        const elapsed = performance.now() - start;
        return JSON.stringify([elapsed, root.childElementCount, upgrades,
            candidate instanceof customElements.get('x-late-511'),
            !!customElements.get('x-late-1023')]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [8193, 1, True, True] or not page_ms > 0:
        raise RuntimeError(f'invalid late upgrades: {result}')
    return page_ms, elapsed


def registry_names(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const types = Array.from({length: 1024}, (_, i) => {
            const type = class extends HTMLElement {};
            customElements.define('x-widget-' + i, type);
            return type;
        });
        const unknown = class extends HTMLElement {};
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < 32768; ++i) {
            const index = i & 1023;
            if (customElements.getName(types[index]) === 'x-widget-' + index &&
                customElements.getName(unknown) === null) ++matches;
        }
        return JSON.stringify([performance.now() - start, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 32768 or not page_ms > 0:
        raise RuntimeError(f'invalid registry lookups: {result}')
    return page_ms, elapsed


def registry_parse(evaluate):
    evaluate('''(() => {
        for (let i = 0; i < 1024; ++i)
            customElements.define('x-widget-' + i, class extends HTMLElement {});
        return true;
    })()''')
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('main');
        const markup = '<section><div><b>label</b></div></section>'.repeat(4096);
        const start = performance.now();
        root.innerHTML = markup;
        const elapsed = performance.now() - start;
        return JSON.stringify([elapsed, root.childElementCount,
            root.querySelectorAll('section > div > b').length, root.textContent === 'label'.repeat(4096),
            !!customElements.get('x-widget-1023')]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *checks = json.loads(result)
    if checks != [4096, 4096, True, True] or not page_ms > 0:
        raise RuntimeError(f'invalid registry parse: {result}')
    return page_ms, elapsed


def range_text(evaluate, *, length=4096, tail=False):
    start = time.perf_counter()
    result = evaluate('''((length, tail) => {
        const root = document.createElement('div');
        root.style.cssText = 'font:16px/24px monospace;white-space:pre';
        if (!tail) root.style.textTransform = 'uppercase';
        root.textContent = 'abcdefgh'.repeat(512);
        document.body.appendChild(root);
        const range = document.createRange();
        range.selectNodeContents(root.firstChild);
        if (tail) {
            const full = range.getBoundingClientRect();
            range.setStart(root.firstChild, root.firstChild.length - length);
            const suffix = range.getBoundingClientRect();
            if (Math.abs(full.right - suffix.right) > 0.1 || suffix.left <= full.left)
                throw Error('selection does not end at the final glyph');
        } else {
            range.setEnd(root.firstChild, length);
        }
        const initial = range.getBoundingClientRect();
        const start = performance.now();
        let matches = 0;
        for (let i = 0; i < 8192; ++i) {
            const rect = range.getBoundingClientRect();
            matches += rect.width === initial.width && rect.left === initial.left && rect.height > 0;
        }
        const elapsed = performance.now() - start;
        root.remove();
        return JSON.stringify([elapsed, matches, initial.width]);
    })(''' + str(length) + ',' + json.dumps(tail) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, width = json.loads(result)
    if matches != 8192 or not 7.8 < width / length < 12.3 or not page_ms > 0:
        raise RuntimeError(f'invalid selected text: {result}')
    return page_ms, elapsed


def range_bounds(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('div');
        root.style.cssText = 'width:256px;font:12px/24px monospace';
        for (let i = 0; i < 512; ++i) {
            const row = document.createElement('div');
            row.textContent = 'Line ' + i;
            root.appendChild(row);
        }
        document.body.appendChild(root);
        const range = document.createRange();
        range.selectNodeContents(root);
        const top = root.getBoundingClientRect().top;
        const start = performance.now();
        let matches = 0;
        for (let i = 0; i < 100; ++i) {
            range.setEnd(root, 512 - i);
            const rect = range.getBoundingClientRect();
            matches += rect.top === top && rect.width === 256 && rect.height === (512 - i) * 24;
        }
        const elapsed = performance.now() - start;
        root.remove();
        return JSON.stringify([elapsed, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 100 or not page_ms > 0:
        raise RuntimeError(f'invalid range bounds: {result}')
    return page_ms, elapsed


def caret_rects(evaluate, warmup=False):
    reads = 64 if warmup else 8192
    start = time.perf_counter()
    result = evaluate('''(reads => {
        const span = document.body.appendChild(document.createElement('span'));
        span.style.cssText = 'position:fixed;left:10px;top:10px;font:20px/1 monospace';
        span.textContent = 'abcdefgh';
        try {
            const box = span.getBoundingClientRect();
            const carets = [1, 3, 5, 7].map(offset => {
                const x = box.left + box.width * offset / 8;
                const caret = document.caretPositionFromPoint(x + 1, box.top + box.height / 2);
                if (caret.offsetNode !== span.firstChild || caret.offset !== offset)
                    throw Error('wrong caret boundary at ' + offset);
                return {caret, x};
            });
            let matches = 0;
            const start = performance.now();
            for (let i = 0; i < reads; ++i) {
                const {caret, x} = carets[i & 3];
                const rect = caret.getClientRect();
                if (rect.height > 0 && Math.abs(rect.left - x) < 1) ++matches;
            }
            const elapsed = performance.now() - start;
            span.style.left = '60px';
            const moved = carets.every(({caret, x}) => Math.abs(caret.getClientRect().left - x - 50) < 1);
            return JSON.stringify([elapsed, matches, moved]);
        } finally { span.remove(); }
    })(''' + str(reads) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches, moved = json.loads(result)
    if matches != reads or not moved or not (page_ms >= 0 if warmup else page_ms > 0):
        raise RuntimeError(f'invalid caret geometry: {result}')
    return page_ms, elapsed


def collapsed_ranges(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('div');
        root.style.display = 'contents';
        for (let i = 0; i < 512; ++i) {
            const child = document.createElement('span');
            child.hidden = true;
            root.appendChild(child);
        }
        document.body.appendChild(root);
        const range = document.createRange();
        const box = document.createElement('div');
        box.style.cssText = 'width:31px;height:17px';
        root.prepend(box);
        range.selectNode(box);
        const control = range.getBoundingClientRect();
        box.remove();
        document.body.offsetHeight;
        let empty = 0;
        const start = performance.now();
        for (let i = 0; i < 8192; ++i) {
            range.setStart(root, i & 511);
            range.collapse(true);
            empty += range.getClientRects().length === 0;
        }
        const elapsed = performance.now() - start;
        root.remove();
        return JSON.stringify([elapsed, empty, control.width, control.height]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, empty, width, height = json.loads(result)
    if (empty, width, height) != (8192, 31, 17) or not page_ms > 0:
        raise RuntimeError(f'invalid collapsed range geometry: {result}')
    return page_ms, elapsed


def child_reorder(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.createElement('div');
        const nodes = Array.from({length: 4096}, () => root.appendChild(document.createTextNode('x')));
        const list = root.childNodes;
        let matches = 0;
        const start = performance.now();
        for (let i = 1; i <= 1024; ++i) {
            root.prepend(root.lastChild);
            matches += list[4094] === nodes[4094 - i];
        }
        const elapsed = performance.now() - start;
        for (let i = 4095; i >= 0; --i)
            if (list[i] !== nodes[(i + 3072) % 4096]) throw Error('wrong reverse order');
        return JSON.stringify([elapsed, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 1024 or not page_ms >= 0:
        raise RuntimeError(f'invalid reordered child list: {result}')
    return page_ms, elapsed


def live_lengths(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const root = document.querySelector('main');
        const rows = root.children;
        const extra = document.createElement('div');
        let matches = 0;
        const start = performance.now();
        for (let k = 0; k < 500; ++k) {
            if (k % 2) extra.remove();
            else root.appendChild(extra);
            const expected = k % 2 ? 500 : 501;
            for (let i = 0; i < 500; ++i) matches += rows.length === expected;
        }
        return JSON.stringify([performance.now() - start, rows.length, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, matches = json.loads(result)
    if count != 500 or matches != 250000 or not page_ms > 0:
        raise RuntimeError(f'invalid live collection lengths: {result}')
    return page_ms, elapsed


def string_reads(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const rows = Array.from(document.querySelectorAll('main div'));
        const expected = rows.map((_, i) => [String(i), 'row ' + i]);
        let matches = 0;
        const start = performance.now();
        for (let k = 0; k < 100; ++k) {
            for (let i = 0; i < rows.length; ++i) {
                matches += rows[i].getAttribute('data-index') === expected[i][0];
                matches += rows[i].textContent === expected[i][1];
            }
        }
        return JSON.stringify([performance.now() - start, rows.length, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, matches = json.loads(result)
    if count != 500 or matches != 100000 or not page_ms > 0:
        raise RuntimeError(f'invalid DOM string reads: {result}')
    return page_ms, elapsed


def attribute_names(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const html = document.createElement('div');
            html.setAttribute('data-id', '7');
            html.setAttribute('data-tag', 'ok');
            const names = ['data-tag', 'DaTa-TaG'];
            const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            svg.setAttribute('viewBox', '0 0 1 1');
            window.compareAttributeNames = count => {
                let matches = 0;
                const start = performance.now();
                for (let i = 0; i < count; ++i) {
                    matches += html.getAttribute('data-id') === '7';
                    matches += html.getAttribute(names[i & 1]) === 'ok';
                    matches += html.getAttribute('data-missing') === null;
                    matches += svg.getAttribute('viewBox') === '0 0 1 1';
                    matches += svg.getAttribute('viewbox') === null;
                }
                return JSON.stringify([performance.now() - start, matches]);
            };
        })()''')
    count = 1000 if warmup else 100000
    start = time.perf_counter()
    result = evaluate(f'window.compareAttributeNames({count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count * 5 or not (page_ms > 0 or warmup and page_ms == 0):
        raise RuntimeError(f'invalid attribute name lookups: {result}')
    return page_ms, elapsed


def parsed_attributes(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const container = document.createElement('div');
            const prefixes = ['abc', 'éxÿ', '界😀'].map(s => s.repeat(340));
            const values = Array.from({length: 8320}, (_, i) =>
                prefixes[i % 3] + i.toString(16).padStart(4, '0'));
            // Parse one block so none of the individual values crosses a DOM setter.
            container.innerHTML = values.map(v => `<i data-value="${v}"></i>`).join('');
            const nodes = Array.from(container.children);
            if (nodes.length !== values.length) throw Error('unexpected element count');
            window.readAttributes = (offset, count) => {
                let units = 0;
                const start = performance.now();
                for (let i = offset; i < offset + count; ++i) {
                    const actual = nodes[i].getAttribute('data-value');
                    if (actual !== values[i]) throw Error('wrong attribute at ' + i);
                    units += actual.length;
                }
                return JSON.stringify([performance.now() - start, units]);
            };
        })()''')
    offset, count = (0, 128) if warmup else (128, 8192)
    start = time.perf_counter()
    result = evaluate(f'window.readAttributes({offset}, {count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, units = json.loads(result)
    if units != count * 1024 or not (page_ms > 0 or warmup and page_ms == 0):
        raise RuntimeError(f'invalid parsed attribute reads: {result}')
    return page_ms, elapsed


def string_churn(evaluate, warmup=False):
    count = 128 if warmup else 16384
    start = time.perf_counter()
    result = evaluate(r'''(count => {
        const el = document.createElement('span');
        const name = {toString() {
            el.setAttribute('data-inner', 'inner');
            return 'p:outer';
        }};
        el.setAttributeNS('urn:test', name, '界\0🚀');
        if (el.getAttribute('data-inner') !== 'inner' || el.getAttributeNS('urn:test', 'outer') !== '界\0🚀')
            throw Error('nested conversion changed an attribute argument');
        const prefix = 'é\0ÿ'.repeat(340);
        const start = performance.now();
        let units = 0;
        for (let i = 0; i < count; ++i) {
            const value = prefix + (count + i).toString(16).padStart(4, '0');
            el.setAttribute('data-value', value);
            const actual = el.getAttribute('data-value');
            if (actual !== value) throw Error('incorrect Latin-1 attribute at ' + i);
            units += actual.length;
        }
        return JSON.stringify([performance.now() - start, units]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, units = json.loads(result)
    if units != count * 1024 or not (page_ms > 0 or (warmup and page_ms == 0)):
        raise RuntimeError(f'invalid attribute churn: {result}')
    return page_ms, elapsed


def encoding(evaluate, iterations=10000):
    script = r'''(n => {
        const encoder = new TextEncoder();
        const source = 'A\u00a2\u20ac\ud83d\ude00Z'.repeat(128);
        const bytes = [0x41, 0xc2, 0xa2, 0xe2, 0x82, 0xac, 0xf0, 0x9f, 0x98, 0x80, 0x5a];
        // Full output, just before Z, and inside the final 4-, 3-, and 2-byte scalar.
        const cases = [[1408, 768, 1408], [1407, 767, 1407], [1406, 765, 1403],
                       [1402, 764, 1400], [1399, 763, 1398]].map(([size, read, written]) => {
            const buffer = new Uint8Array(size + 16);
            buffer.fill(0xa5);
            return {buffer, view: buffer.subarray(7, 7 + size), read, written};
        });
        function checkCounts(result, test) {
            if (result.read !== test.read || result.written !== test.written)
                throw new Error('incorrect encodeInto read/written: ' + JSON.stringify(result));
        }
        function checkBytes(test) {
            for (let i = 0; i < test.buffer.length; ++i) {
                const expected = i >= 7 && i < 7 + test.written ? bytes[(i - 7) % 11] : 0xa5;
                if (test.buffer[i] !== expected)
                    throw new Error('incorrect encodeInto byte or offset guard at ' + i);
            }
        }
        for (const test of cases) {
            checkCounts(encoder.encodeInto(source, test.view), test);
            checkBytes(test);
        }
        let calls = 0, read = 0, written = 0;
        const start = performance.now();
        for (let k = 0; k < n; ++k) {
            for (const test of cases) {
                const result = encoder.encodeInto(source, test.view);
                checkCounts(result, test);
                read += result.read;
                written += result.written;
                ++calls;
            }
        }
        const elapsed = performance.now() - start;
        for (const test of cases) checkBytes(test);
        return JSON.stringify([elapsed, calls, read, written]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, read, written = json.loads(result)
    # A 500-call warmup can finish within one coarse browser clock tick.
    if (calls != 5 * iterations or read != 3827 * iterations or written != 7016 * iterations
            or not page_ms >= 0 or (iterations == 10000 and page_ms == 0)):
        raise RuntimeError(f'invalid TextEncoder.encodeInto: {result}')
    return page_ms, elapsed


def encoding_prefix(evaluate, suffix_length=262144):
    script = r'''(n => {
        const encoder = new TextEncoder(), buffer = new Uint8Array(20);
        const suffix = 'x'.repeat(n);
        const cases = [
            ['AB', 0, 0, []], ['😀', 3, 0, []], ['AB', 1, 1, [65]],
            ['A¢', 2, 1, [65]], ['A¢', 3, 2, [65, 194, 162]],
            ['A€', 3, 1, [65]], ['A€', 4, 2, [65, 226, 130, 172]],
            ['A😀', 2, 1, [65]], ['A😀', 4, 1, [65]], ['A😀', 5, 3, [65, 240, 159, 152, 128]],
            ['A\ud800', 3, 1, [65]], ['A\ud800', 4, 2, [65, 239, 191, 189]],
            ['A\udc00', 4, 2, [65, 239, 191, 189]], ['\0😀', 5, 3, [0, 240, 159, 152, 128]]
        ].map(([prefix, size, read, output]) => [prefix + suffix, buffer.subarray(7, 7 + size), read, output]);
        function check([source, view, read, output]) {
            buffer.fill(165);
            const result = encoder.encodeInto(source, view);
            if (result.read !== read || result.written !== output.length ||
                buffer.some((byte, i) => byte !== (output[i - 7] ?? 165)))
                throw Error('incorrect encodeInto prefix or guard at capacity ' + view.length);
            return result.written;
        }
        cases.forEach(check);
        let written = 0;
        const start = performance.now();
        for (let i = 0; i < 10; ++i) for (const test of cases) written += check(test);
        return JSON.stringify([performance.now() - start, written]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({suffix_length})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, written = json.loads(result)
    if written != 310 or not page_ms >= 0:
        raise RuntimeError(f'invalid TextEncoder prefix: {result}')
    return page_ms, elapsed


def encoder_stream(evaluate, iterations=32):
    script = '''(n => {
        window.encoderStreamResult = 'pending';
        const source = 'A'.repeat(8192);
        const stream = new TextEncoderStream();
        const writer = stream.writable.getWriter();
        const reader = stream.readable.getReader();
        let writes = 0, chunks = 0, bytes = 0;
        const start = performance.now();
        (async () => {
            for (let k = 0; k < n; ++k) {
                // One pending read/write pair bounds queues even on older renderers.
                const pending = reader.read();
                await writer.write(source);
                ++writes;
                const chunk = await pending;
                if (chunk.done !== false || !(chunk.value instanceof Uint8Array) ||
                    chunk.value.length !== source.length)
                    throw new Error('incorrect encoder stream chunk at ' + k);
                for (let i = 0; i < chunk.value.length; ++i) {
                    if (chunk.value[i] !== 65)
                        throw new Error('incorrect encoder stream byte at ' + k + ':' + i);
                }
                ++chunks;
                bytes += chunk.value.length;
            }
            const closing = writer.close();
            const end = await reader.read();
            if (end.done !== true || end.value !== undefined)
                throw new Error('encoder stream emitted data on close');
            await closing;
            await writer.closed;
            await reader.closed;
            const again = await reader.read();
            if (again.done !== true || again.value !== undefined)
                throw new Error('encoder stream did not stay closed');
            const elapsed = performance.now() - start;
            writer.releaseLock();
            reader.releaseLock();
            window.encoderStreamResult = JSON.stringify([elapsed, writes, chunks, bytes]);
        })().catch(error => { window.encoderStreamResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({iterations})') != 'started':
        raise RuntimeError('encoder stream batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.encoderStreamResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or data[1:] != [iterations, iterations, iterations * 8192]):
                raise RuntimeError(f'invalid TextEncoderStream batch: {result}')
            evaluate('delete window.encoderStreamResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'encoder stream did not finish {iterations} writes')


def stream_queue(evaluate, iterations=200, *, time_reads=False):
    script = '''((n, timeReads) => {
        window.streamQueueResult = 'pending';
        const streams = [], controllers = [];
        // Capture controllers before timing; omit a strategy to use the default size.
        for (let k = 0; k < n; ++k)
            streams.push(new ReadableStream({start(controller) { controllers.push(controller); }}));
        const start = performance.now();
        for (let k = 0; k < n; ++k) {
            const controller = controllers[k];
            if (controller.desiredSize !== 1)
                throw new Error('incorrect initial desiredSize at ' + k);
            for (let i = 0; i < 100; ++i) {
                controller.enqueue(k * 100 + i);
                if (controller.desiredSize !== -i)
                    throw new Error('incorrect queued desiredSize at ' + k + ':' + i);
            }
            controller.close();
            if (controller.desiredSize !== -99)
                throw new Error('close discarded queued size at ' + k);
        }
        const elapsed = performance.now() - start;
        // Consumption validates the actual queue, outside the enqueue timer.
        (async () => {
            let chunks = 0, checksum = 0;
            const readStart = timeReads ? performance.now() : 0;
            for (let k = 0; k < n; ++k) {
                const reader = streams[k].getReader();
                for (let i = 0; i < 100; ++i) {
                    const chunk = await reader.read();
                    if (chunk.done !== false || chunk.value !== k * 100 + i)
                        throw new Error('incorrect queued chunk at ' + k + ':' + i);
                    ++chunks;
                    checksum += chunk.value;
                }
                const end = await reader.read();
                if (end.done !== true || end.value !== undefined || controllers[k].desiredSize !== 0)
                    throw new Error('stream queue did not close at ' + k);
                await reader.closed;
                reader.releaseLock();
            }
            const pageMs = timeReads ? performance.now() - readStart : elapsed;
            window.streamQueueResult = JSON.stringify([pageMs, n, chunks, checksum]);
        })().catch(error => { window.streamQueueResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({iterations}, {json.dumps(time_reads)})') != 'started':
        raise RuntimeError('stream queue batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.streamQueueResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            count = iterations * 100
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or (iterations == 200 and data[0] == 0)
                    or data[1:] != [iterations, count, count * (count - 1) // 2]):
                raise RuntimeError(f'invalid ReadableStream queue: {result}')
            evaluate('delete window.streamQueueResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'stream queue did not finish {iterations} streams')


def stream_pipe(evaluate, chunks=5000):
    script = '''(n => {
        window.streamPipeResult = 'pending';
        (async () => {
            // Prefill outside the pipe timer, with the default stream strategy.
            const source = new ReadableStream({start(controller) {
                for (let i = 0; i < n; ++i) controller.enqueue(i);
                controller.close();
            }});
            let count = 0, checksum = 0, closes = 0, stalls = 0, stalled = false;
            const sink = new WritableStream({
                write(value) {
                    if (stalled || closes !== 0 || value !== count)
                        throw new Error('incorrect piped chunk or overlapping write at ' + count);
                    ++count;
                    checksum += value;
                    if (count % 100 === 0) {
                        stalled = true;
                        return Promise.resolve().then(() => {
                            stalled = false;
                            ++stalls;
                        });
                    }
                },
                close() {
                    if (stalled || count !== n || closes !== 0)
                        throw new Error('pipe closed before all writes settled');
                    ++closes;
                }
            });
            if (source.locked || sink.locked)
                throw new Error('pipe streams initially locked');
            const start = performance.now();
            const completion = source.pipeTo(sink);
            if (!source.locked || !sink.locked)
                throw new Error('pipe did not acquire both locks');
            await completion;
            const elapsed = performance.now() - start;
            if (source.locked || sink.locked || stalled || count !== n || closes !== 1 ||
                stalls !== Math.floor(n / 100) || checksum !== n * (n - 1) / 2)
                throw new Error('incorrect pipe completion, close or released locks');
            window.streamPipeResult = JSON.stringify([elapsed, count, checksum, closes, stalls]);
        })().catch(error => { window.streamPipeResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({chunks})') != 'started':
        raise RuntimeError('stream pipe batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.streamPipeResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 5 or not data[0] >= 0
                    or (chunks == 5000 and data[0] == 0)
                    or data[1:] != [chunks, chunks * (chunks - 1) // 2, 1, chunks // 100]):
                raise RuntimeError(f'invalid ReadableStream pipe: {result}')
            evaluate('delete window.streamPipeResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'stream pipe did not finish {chunks} chunks')


def stream_write(evaluate, chunks=5000):
    # A separate rejecting stream is a correctness control, outside both timers.
    if evaluate('''(() => {
        window.streamWriteControl = 'pending';
        (async () => {
            const reason = {message: 'stream write control'};
            let writes = 0, closes = 0;
            const sink = new WritableStream({
                write() { ++writes; return Promise.reject(reason); },
                close() { ++closes; }
            });
            const writer = sink.getWriter();
            const closed = writer.closed.then(() => false, error => error === reason);
            let rejected = 0, closeRejected = false;
            try { await writer.write(0); }
            catch (error) { if (error === reason) ++rejected; else throw error; }
            try { await writer.write(1); }
            catch (error) { if (error === reason) ++rejected; else throw error; }
            try { await writer.close(); }
            catch (error) { if (error instanceof TypeError) closeRejected = true; else throw error; }
            if (!await closed || rejected !== 2 || !closeRejected || writes !== 1 || closes !== 0 ||
                !sink.locked || writer.desiredSize !== null)
                throw new Error('incorrect rejected write reason, terminal state or lock');
            writer.releaseLock();
            if (sink.locked) throw new Error('rejected writer did not release lock');
            window.streamWriteControl = 'passed';
        })().catch(error => { window.streamWriteControl = String(error); });
        return 'started';
    })()''') != 'started':
        raise RuntimeError('stream write control did not start')
    control_start = time.perf_counter()
    while time.perf_counter() - control_start < 15:
        result = evaluate('window.streamWriteControl')
        if result != 'pending':
            evaluate('delete window.streamWriteControl')
            if result != 'passed':
                raise RuntimeError(f'invalid WritableStream rejection control: {result}')
            break
        time.sleep(0.005)
    else:
        raise TimeoutError('stream write rejection control did not finish')

    script = '''(n => {
        window.streamWriteResult = 'pending';
        (async () => {
            let count = 0, checksum = 0, closes = 0;
            const sink = new WritableStream({
                write(value) {
                    if (closes !== 0 || value !== count)
                        throw new Error('incorrect written chunk or FIFO order at ' + count);
                    ++count;
                    checksum += value;
                },
                close() {
                    if (count !== n || closes !== 0)
                        throw new Error('writer closed before all writes');
                    ++closes;
                }
            });
            if (sink.locked) throw new Error('write sink initially locked');
            const writer = sink.getWriter();
            if (!sink.locked) throw new Error('writer did not acquire lock');
            const start = performance.now();
            for (let i = 0; i < n; ++i) await writer.write(i);
            await writer.close();
            const elapsed = performance.now() - start;
            await writer.closed;
            if (!sink.locked || count !== n || closes !== 1 || checksum !== n * (n - 1) / 2 ||
                writer.desiredSize !== 0)
                throw new Error('incorrect writer completion, checksum or terminal lock');
            writer.releaseLock();
            if (sink.locked) throw new Error('closed writer did not release lock');
            window.streamWriteResult = JSON.stringify([elapsed, count, checksum, closes]);
        })().catch(error => { window.streamWriteResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({chunks})') != 'started':
        raise RuntimeError('stream write batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.streamWriteResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or (chunks == 5000 and data[0] == 0)
                    or data[1:] != [chunks, chunks * (chunks - 1) // 2, 1]):
                raise RuntimeError(f'invalid WritableStream writes: {result}')
            evaluate('delete window.streamWriteResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'stream writer did not finish {chunks} writes and close')


def header_iteration(evaluate, passes=100):
    # Mutate a separate header list between next() calls, outside both timers.
    if evaluate('''(() => {
        const headers = new Headers([
            ['i', 'last'], ['g', 'delete'], ['e', 'old'], ['c', 'first'], ['a', 'start']
        ]);
        const iterator = headers.entries();
        function expect(name, value) {
            const step = iterator.next();
            if (step.done || step.value[0] !== name || step.value[1] !== value)
                throw new Error('incorrect live Headers entry for ' + name);
        }
        expect('a', 'start');
        headers.append('b', 'inserted');
        expect('b', 'inserted');
        headers.append('C', 'second');
        expect('c', 'first, second');
        headers.set('e', 'replacement');
        expect('e', 'replacement');
        headers.delete('g');
        expect('i', 'last');
        const end = iterator.next();
        if (!end.done || end.value !== undefined)
            throw new Error('live Headers iterator did not finish');
        return 'passed';
    })()''') != 'passed':
        raise RuntimeError('Headers mutation control did not pass')

    script = '''(n => {
        const headers = new Headers();
        const names = [], values = [];
        for (let i = 0; i < 64; ++i) {
            names.push('x-header-' + (i < 10 ? '0' : '') + i);
            values.push('first-' + i + ', second-' + i);
        }
        for (let i = 63; i >= 0; --i) {
            headers.append(names[i], 'first-' + i);
            headers.append(names[i].toUpperCase(), 'second-' + i);
        }
        let count = 0, checksum = 0;
        const start = performance.now();
        for (let pass = 0; pass < n; ++pass) {
            let index = 0;
            for (const [name, value] of headers) {
                if (index >= 64 || name !== names[index] || value !== values[index])
                    throw new Error('incorrect Headers order or combined value at ' + pass + ':' + index);
                checksum += index;
                ++index;
                ++count;
            }
            if (index !== 64) throw new Error('incorrect Headers entry count at ' + pass);
        }
        return JSON.stringify([performance.now() - start, count, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({passes})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, checksum = json.loads(result)
    if (count != passes * 64 or checksum != passes * 64 * 63 // 2
            or not page_ms >= 0 or (passes == 100 and page_ms == 0)):
        raise RuntimeError(f'invalid Headers iteration: {result}')
    return page_ms, elapsed


def blob_slices(evaluate, reads=128):
    script = '''(n => {
        window.blobSlicesResult = 'pending';
        (async () => {
            const size = 8 * 1024 * 1024, length = 4096;
            const source = new Uint8Array(size);
            function expected(offset) {
                return ((offset * 31) ^ (offset >>> 8) ^ ((offset >>> 16) * 17) ^ 0xa5) & 255;
            }
            for (let i = 0; i < size; ++i) source[i] = expected(i);
            const blob = new Blob([source]);
            // Blob construction must snapshot its source, not retain mutable bytes.
            source.fill(0);
            const offsets = Array.from({length: n}, (_, k) => 4099 + k * 60013);
            const buffers = new Array(n);
            function slice(k) {
                const offset = offsets[k];
                return k % 2 ? blob.slice(offset - 113, offset + length + 251).slice(113, 113 + length)
                             : blob.slice(offset, offset + length);
            }
            const start = performance.now();
            for (let k = 0; k < n; ++k) buffers[k] = await slice(k).arrayBuffer();
            const elapsed = performance.now() - start;
            // Every byte and both forms of mutation isolation are checked after timing.
            function check(buffer, k) {
                if (!(buffer instanceof ArrayBuffer) || buffer.byteLength !== length)
                    throw new Error('incorrect Blob slice buffer at ' + k);
                const bytes = new Uint8Array(buffer);
                for (let i = 0; i < length; ++i) {
                    if (bytes[i] !== expected(offsets[k] + i))
                        throw new Error('incorrect Blob slice byte at ' + k + ':' + i);
                }
            }
            if (blob.size !== size || new Set(buffers).size !== n)
                throw new Error('incorrect Blob size or reused arrayBuffer identity');
            for (let k = 0; k < n; ++k) check(buffers[k], k);
            for (const buffer of buffers) new Uint8Array(buffer).fill(0x3c);
            for (let k = 0; k < n; ++k) {
                const fresh = await slice(k).arrayBuffer();
                check(fresh, k);
                const mutated = new Uint8Array(buffers[k]);
                for (let i = 0; i < length; ++i) {
                    if (mutated[i] !== 0x3c)
                        throw new Error('Blob read changed an earlier arrayBuffer at ' + k + ':' + i);
                }
            }
            window.blobSlicesResult = JSON.stringify([elapsed, n, n * length, n]);
        })().catch(error => { window.blobSlicesResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({reads})') != 'started':
        raise RuntimeError('Blob slice batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.blobSlicesResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or data[1:] != [reads, reads * 4096, reads]):
                raise RuntimeError(f'invalid Blob slices: {result}')
            evaluate('delete window.blobSlicesResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'Blob slices did not finish {reads} reads and isolation checks')


def blob_stream(evaluate, size=8 * 1024 * 1024):
    script = '''(size => {
        window.blobStreamResult = 'pending';
        (async () => {
            const source = new Uint8Array(size);
            function expected(offset) {
                return ((offset * 31) ^ (offset >>> 8) ^ ((offset >>> 16) * 17) ^ 0xa5) & 255;
            }
            for (let i = 0; i < size; ++i) source[i] = expected(i);
            const blob = new Blob([source]);
            source.fill(0);
            const chunks = [];
            let end;
            const start = performance.now();
            const stream = blob.stream(), reader = stream.getReader();
            while (true) {
                const step = await reader.read();
                if (step.done) { end = step; break; }
                chunks.push(step.value);
            }
            const elapsed = performance.now() - start;
            // Chunk sizes are engine-defined; check all bytes using absolute offsets.
            let total = 0;
            for (const chunk of chunks) {
                if (!(chunk instanceof Uint8Array) || total + chunk.byteLength > size)
                    throw new Error('incorrect Blob stream chunk at ' + total);
                for (let i = 0; i < chunk.byteLength; ++i) {
                    if (chunk[i] !== expected(total + i))
                        throw new Error('incorrect Blob stream byte at ' + (total + i));
                }
                total += chunk.byteLength;
            }
            const again = await reader.read();
            await reader.closed;
            if (blob.size !== size || total !== size || end.done !== true || end.value !== undefined
                    || again.done !== true || again.value !== undefined)
                throw new Error('incorrect Blob stream size or EOF');
            reader.releaseLock();
            if (stream.locked) throw new Error('Blob stream lock was not released');
            // Mutating results must not change the Blob or be undone by a fresh stream.
            for (const chunk of chunks) chunk.fill(0x3c);
            const fresh = blob.stream().getReader();
            let verified = 0;
            while (true) {
                const step = await fresh.read();
                if (step.done) {
                    if (step.done !== true || step.value !== undefined)
                        throw new Error('incorrect fresh Blob stream EOF');
                    break;
                }
                const chunk = step.value;
                if (!(chunk instanceof Uint8Array) || verified + chunk.byteLength > size)
                    throw new Error('incorrect fresh Blob stream chunk at ' + verified);
                for (let i = 0; i < chunk.byteLength; ++i) {
                    if (chunk[i] !== expected(verified + i))
                        throw new Error('Blob stream result mutated its source at ' + (verified + i));
                }
                verified += chunk.byteLength;
            }
            fresh.releaseLock();
            if (verified !== size) throw new Error('incorrect fresh Blob stream length');
            for (const chunk of chunks) {
                for (let i = 0; i < chunk.byteLength; ++i) {
                    if (chunk[i] !== 0x3c)
                        throw new Error('fresh Blob stream changed an earlier result');
                }
            }
            window.blobStreamResult = JSON.stringify([elapsed, total, verified]);
        })().catch(error => { window.blobStreamResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({size})') != 'started':
        raise RuntimeError('Blob stream batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.blobStreamResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            evaluate('delete window.blobStreamResult')
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 3 or not data[0] >= 0
                    or (size == 8 * 1024 * 1024 and data[0] == 0)
                    or data[1:] != [size, size]):
                raise RuntimeError(f'invalid Blob stream: {result}')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'Blob stream did not drain {size} bytes and finish isolation checks')


def blob_text(evaluate, reads=100):
    script = r'''(n => {
        window.blobTextResult = 'pending';
        (async () => {
            const size = 64 * 1024;
            const source = new Uint8Array(size);
            source.fill(0x78);
            source.set([0xef, 0xbb, 0xbf]);
            // ASCII, 2/3/4-byte scalars, invalid lead and interrupted sequence.
            const pattern = [0x41, 0xc2, 0xa2, 0xe2, 0x82, 0xac, 0xf0, 0x9f,
                             0x98, 0x80, 0xff, 0xe2, 0x28, 0xa1, 0x00, 0x5a];
            for (let i = 0; i < 4095; ++i) source.set(pattern, 3 + i * pattern.length);
            // An incomplete final scalar must produce one replacement character.
            source.set([0xe2, 0x82], size - 2);
            const expected = 'A\u00a2\u20ac\ud83d\ude00\ufffd\ufffd(\ufffd\0Z'.repeat(4095)
                           + 'x'.repeat(11) + '\ufffd';
            const blob = new Blob([source]);
            if (blob.size !== size || expected.length !== 45057)
                throw new Error('incorrect Blob text setup');
            let calls = 0, characters = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                const text = await blob.text();
                if (text !== expected)
                    throw new Error('incorrect Blob UTF-8 text or BOM removal at ' + k);
                ++calls;
                characters += text.length;
            }
            const elapsed = performance.now() - start;
            window.blobTextResult = JSON.stringify([elapsed, calls, blob.size, characters]);
        })().catch(error => { window.blobTextResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({reads})') != 'started':
        raise RuntimeError('Blob text batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.blobTextResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or (reads == 100 and data[0] == 0)
                    or data[1:] != [reads, 64 * 1024, reads * 45057]):
                raise RuntimeError(f'invalid Blob text: {result}')
            evaluate('delete window.blobTextResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'Blob text did not finish {reads} checked reads')


def cached_imports(evaluate, count=1000):
    script = '''(n => {
        window.importResult = 'pending';
        const element = document.createElement('script');
        element.textContent = ` (async n => {
            const urls = [];
            const moduleURL = source => {
                const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
                urls.push(url);
                return url;
            };
            try {
                window.moduleRuns = 0;
                let url = moduleURL('++window.moduleRuns; export let value = 0; export function inc(){ ++value; }');
                for (let i = 0; i < 8; ++i)
                    url = moduleURL('export * from ' + JSON.stringify(url) + '; ++window.moduleRuns;');
                const first = await import(url);
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    const next = await import(url);
                    if (next !== first || next.value !== i) throw Error('stale namespace at ' + i);
                    next.inc();
                }
                window.importResult = JSON.stringify([performance.now() - start, first.value, window.moduleRuns]);
            } finally {
                for (const url of urls) URL.revokeObjectURL(url);
                delete window.moduleRuns;
            }
        })(${n}).catch(error => { window.importResult = JSON.stringify(String(error)); });`;
        document.head.appendChild(element);
        element.remove();
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({count})') != 'started':
        raise RuntimeError('module batch did not start')
    while time.perf_counter() - start < 30:
        result = evaluate('window.importResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if not isinstance(data, list) or data[1:] != [count, 9] or not data[0] >= 0:
                raise RuntimeError(f'invalid module reuse: {result}')
            evaluate('delete window.importResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError('cached imports did not finish')


def module_blockers(evaluate, count=16384):
    script = '''(n => {
        localStorage.removeItem('modules');
        const frame = document.createElement('iframe');
        const source = Array.from({length:n}, (_, i) =>
            `<script type=module>calls.push(${i})</script>`).join('');
        frame.srcdoc = '<!doctype html><script>window.calls=[];window.t0=performance.now()</script>' + source +
            `<script>document.addEventListener('DOMContentLoaded',()=>window.atDCL=calls.length);
            window.addEventListener('load',()=>{
                localStorage.modules=JSON.stringify([performance.now()-t0, window.atDCL, calls.length, calls.every((v,i)=>v===i)]);
            })</script>`;
        document.body.appendChild(frame);
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({count})') != 'started':
        raise RuntimeError('module frame did not start')
    while time.perf_counter() - start < 30:
        result = evaluate('localStorage.modules || "pending"')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if data[1:] != [count, count, True] or not data[0] >= 0:
                raise RuntimeError(f'invalid module frame: {result}')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError('module frame did not load')


def shared_imports(evaluate, count=100):
    script = '''(n => {
        window.sharedResult = 'pending';
        const element = document.createElement('script');
        element.textContent = `(async n => {
            const urls = [];
            function moduleURL(source) {
                const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
                urls.push(url);
                return url;
            }
            try {
                window.moduleRuns = 0;
                const leaves = Array.from({length:256}, (_, i) =>
                    moduleURL('++window.moduleRuns; export const v=' + i));
                const hub = moduleURL(leaves.map((url, i) =>
                    'import {v as v' + i + '} from ' + JSON.stringify(url) + ';').join('') +
                    'export const sum=' + leaves.map((_, i) => 'v' + i).join('+') + '; export const key={};');
                const first = await import(hub);
                const roots = Array.from({length:n}, (_, i) =>
                    moduleURL('export * from ' + JSON.stringify(hub) + '; export const id=' + i));
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    const next = await import(roots[i]);
                    if (next.key !== first.key || !next.key || next.id !== i || next.sum !== 32640)
                        throw Error('incorrect shared import at ' + i);
                }
                window.sharedResult = JSON.stringify([performance.now() - start, window.moduleRuns, n]);
            } finally {
                for (const url of urls) URL.revokeObjectURL(url);
                delete window.moduleRuns;
            }
        })(${n}).catch(error => { window.sharedResult = JSON.stringify(String(error)); });`;
        document.head.appendChild(element);
        element.remove();
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({count})') != 'started':
        raise RuntimeError('shared imports did not start')
    while time.perf_counter() - start < 30:
        result = evaluate('window.sharedResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if not isinstance(data, list) or data[1:] != [256, count] or not data[0] >= 0:
                raise RuntimeError(f'invalid shared imports: {result}')
            evaluate('delete window.sharedResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError('shared imports did not finish')


def module_fanout(evaluate, graphs=100):
    script = '''(n => {
        window.fanoutResult = 'pending';
        const element = document.createElement('script');
        element.textContent = `(async n => {
            const urls = [];
            const moduleURL = source => {
                const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
                urls.push(url);
                return url;
            };
            try {
                window.leafRuns = window.rootRuns = 0;
                let fulfilled = 0, rejected = 0;
                const start = performance.now();
                for (let i = 1; i <= n; ++i) {
                    const fails = i % 10 === 0;
                    const leaf = moduleURL('++window.leafRuns; export const id = ' + i + ';');
                    const root = moduleURL('import {id} from ' + JSON.stringify(leaf) +
                        '; ++window.rootRuns; export {id};' + (fails ? 'throw Error("graph " + id);' : ''));
                    const results = await Promise.allSettled(Array.from({length: 16}, () => import(root)));
                    for (const result of results) {
                        if (fails) {
                            if (result.status !== 'rejected' || result.reason !== results[0].reason ||
                                !(result.reason instanceof Error) || result.reason.message !== 'graph ' + i)
                                throw Error('wrong rejection at graph ' + i + ': ' + result.reason);
                            ++rejected;
                        } else {
                            if (result.status !== 'fulfilled' || result.value !== results[0].value || result.value.id !== i)
                                throw Error('wrong namespace at graph ' + i + ': ' + result.reason);
                            ++fulfilled;
                        }
                    }
                    if (window.leafRuns !== i || window.rootRuns !== i)
                        throw Error('wrong evaluation count at graph ' + i);
                }
                window.fanoutResult = JSON.stringify([performance.now() - start, fulfilled, rejected,
                                                       window.leafRuns, window.rootRuns]);
            } finally {
                for (const url of urls) URL.revokeObjectURL(url);
                delete window.leafRuns;
                delete window.rootRuns;
            }
        })(${n}).catch(error => { window.fanoutResult = JSON.stringify(String(error)); });`;
        document.head.appendChild(element);
        element.remove();
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({graphs})') != 'started':
        raise RuntimeError('module fanout did not start')
    while time.perf_counter() - start < 30:
        result = evaluate('window.fanoutResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            failures = graphs // 10
            expected = [(graphs - failures) * 16, failures * 16, graphs, graphs]
            if not isinstance(data, list) or data[1:] != expected or not data[0] >= 0:
                raise RuntimeError(f'invalid module fanout: {result}')
            evaluate('delete window.fanoutResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError('module fanout did not finish')


def import_map_resolve(evaluate, warmup=False):
    keys, calls = (32, 320) if warmup else (1024, 10240)
    prefix = 'warm-resolve-' if warmup else 'resolve-'
    script = '''((keys, calls, prefix) => {
        window.importMapResolveReady = 'pending';
        if (prefix === 'warm-resolve-') {
            const imports = {};
            for (const [name, count] of [['warm-resolve-', 32], ['resolve-', 1024]]) {
                for (let i = 0; i < count; ++i)
                    imports[name + i] = 'https://import-map.invalid/target/' + i + '.js';
            }
            const map = document.createElement('script');
            map.type = 'importmap';
            map.textContent = JSON.stringify({imports});
            document.head.appendChild(map);
        }
        const module = document.createElement('script');
        module.type = 'module';
        module.onerror = () => { window.importMapResolveReady = 'module error'; };
        module.textContent = `(() => {
            try {
                const keys = ${keys}, calls = ${calls}, prefix = ${JSON.stringify(prefix)};
                const names = Array.from({length: keys}, (_, i) => prefix + i);
                const expected = Array.from({length: keys},
                    (_, i) => 'https://import-map.invalid/target/' + i + '.js');
                window.compareImportMapResolve = () => {
                    let checked = 0, checksum = 0;
                    const start = performance.now();
                    for (let k = 0; k < calls; ++k) {
                        const i = k % keys;
                        const actual = import.meta.resolve(names[i]);
                        if (actual !== expected[i])
                            throw new Error('incorrect resolved URL at ' + k + ': ' + actual);
                        ++checked;
                        checksum += i;
                    }
                    return JSON.stringify([performance.now() - start, checked, keys, checksum]);
                };
                window.importMapResolveReady = 'ready';
            } catch (error) { window.importMapResolveReady = String(error); }
        })();`;
        document.head.appendChild(module);
        return 'started';
    })'''
    if evaluate(f'{script}({keys}, {calls}, {json.dumps(prefix)})') != 'started':
        raise RuntimeError('import map resolve setup did not start')
    deadline = time.perf_counter() + 30
    while time.perf_counter() < deadline:
        result = evaluate('window.importMapResolveReady')
        if result == 'ready':
            break
        if result != 'pending':
            raise RuntimeError(f'import map resolve setup failed: {result}')
        time.sleep(0.005)
    else:
        raise TimeoutError('import map resolve module did not become ready')
    start = time.perf_counter()
    result = evaluate('window.compareImportMapResolve()')
    elapsed = (time.perf_counter() - start) * 1000
    data = json.loads(result)
    expected = [calls, keys, (calls // keys) * keys * (keys - 1) // 2]
    if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
            or data[1:] != expected):
        raise RuntimeError(f'invalid import map resolve: {result}')
    evaluate('delete window.compareImportMapResolve; delete window.importMapResolveReady')
    return data[0], elapsed


def module_url_resolve(evaluate, warmup=False):
    calls, prefix = (320, 'warm-') if warmup else (20000, 'module-')
    script = '''((calls, prefix) => {
        window.moduleUrlReady = 'pending';
        const root = 'https://module-url.invalid/' + 'long-directory/'.repeat(64);
        const base = document.createElement('base');
        base.href = root + 'src/main.js';
        document.head.appendChild(base);
        const names = Array.from({length: calls}, (_, i) => '../lib/' + prefix + i + '.js');
        const expected = Array.from({length: calls}, (_, i) => root + 'lib/' + prefix + i + '.js');
        const module = document.createElement('script');
        module.type = 'module';
        module.onerror = () => { window.moduleUrlReady = 'module error'; };
        module.textContent = `window.resolveModuleUrl = name => import.meta.resolve(name);
                              window.moduleUrlReady = 'ready';`;
        document.head.appendChild(module);
        window.compareModuleUrl = () => {
            const resolve = window.resolveModuleUrl;
            let checked = 0;
            const start = performance.now();
            for (; checked < calls; ++checked) {
                const actual = resolve(names[checked]);
                if (actual !== expected[checked])
                    throw new Error('incorrect resolved URL at ' + checked + ': ' + actual);
            }
            return JSON.stringify([performance.now() - start, checked]);
        };
        window.clearModuleUrl = () => {
            names.length = expected.length = 0;
            module.remove();
            base.remove();
            delete window.compareModuleUrl;
            delete window.resolveModuleUrl;
            delete window.moduleUrlReady;
            delete window.clearModuleUrl;
        };
        return 'started';
    })'''
    if evaluate(f'{script}({calls}, {json.dumps(prefix)})') != 'started':
        raise RuntimeError('module URL resolve setup did not start')
    deadline = time.perf_counter() + 30
    while time.perf_counter() < deadline:
        result = evaluate('window.moduleUrlReady')
        if result == 'ready':
            break
        if result != 'pending':
            raise RuntimeError(f'module URL resolve setup failed: {result}')
        time.sleep(0.005)
    else:
        raise TimeoutError('module URL resolve module did not become ready')
    start = time.perf_counter()
    result = evaluate('window.compareModuleUrl()')
    elapsed = (time.perf_counter() - start) * 1000
    evaluate('window.clearModuleUrl(); "cleared"')
    page_ms, checked = json.loads(result)
    if checked != calls or not page_ms >= 0:
        raise RuntimeError(f'invalid module URL resolve: {result}')
    return page_ms, elapsed


def blob_range(evaluate, reads=64):
    script = '''(n => {
        window.blobRangeResult = 'pending';
        (async () => {
            const size = 8 * 1024 * 1024, length = 4096;
            const source = new Uint8Array(size);
            function expected(offset) {
                return ((offset * 31) ^ (offset >>> 8) ^ ((offset >>> 16) * 17) ^ 0xa5) & 255;
            }
            for (let i = 0; i < size; ++i) source[i] = expected(i);
            const blob = new Blob([source]);
            const offsets = Array.from({length: n}, (_, k) => 4099 + k * 120013);
            const requests = offsets.map(offset => ({headers: {
                Range: 'bytes=' + offset + '-' + (offset + length - 1)
            }}));
            const responses = new Array(n), buffers = new Array(n);
            const url = URL.createObjectURL(blob);
            let elapsed;
            try {
                const start = performance.now();
                for (let k = 0; k < n; ++k) {
                    responses[k] = await fetch(url, requests[k]);
                    buffers[k] = await responses[k].arrayBuffer();
                }
                elapsed = performance.now() - start;
                // Metadata and every consumed byte are checked outside page timing.
                if (blob.size !== size)
                    throw new Error('incorrect Blob range source size');
                for (let k = 0; k < n; ++k) {
                    const response = responses[k], buffer = buffers[k];
                    const range = 'bytes ' + offsets[k] + '-' + (offsets[k] + length - 1) + '/' + size;
                    if (response.status !== 206 || response.headers.get('Content-Length') !== String(length)
                            || response.headers.get('Content-Range') !== range
                            || !(buffer instanceof ArrayBuffer) || buffer.byteLength !== length)
                        throw new Error('incorrect Blob range status, length or Content-Range at ' + k);
                    const bytes = new Uint8Array(buffer);
                    for (let i = 0; i < length; ++i) {
                        if (bytes[i] !== expected(offsets[k] + i))
                            throw new Error('incorrect Blob range byte at ' + k + ':' + i);
                    }
                }
            } finally {
                URL.revokeObjectURL(url);
            }
            window.blobRangeResult = JSON.stringify([elapsed, n, n * length, size]);
        })().catch(error => { window.blobRangeResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({reads})') != 'started':
        raise RuntimeError('Blob range batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.blobRangeResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            evaluate('delete window.blobRangeResult')
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or (reads == 64 and data[0] == 0)
                    or data[1:] != [reads, reads * 4096, 8 * 1024 * 1024]):
                raise RuntimeError(f'invalid Blob range reads: {result}')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'Blob range did not finish {reads} checked reads')


def structured_clone(evaluate, iterations=5000):
    script = r'''(n => {
        const buffer = new ArrayBuffer(16);
        const bytes = new Uint8Array(buffer);
        for (let i = 0; i < bytes.length; ++i) bytes[i] = 10 + i;
        const shared = {value: 'shared'};
        const source = {first: shared, second: shared, date: new Date(1700000000123),
                        buffer, view: new Uint8Array(buffer, 4, 4)};
        source.self = source;
        source.map = new Map([[shared, source], [source, shared]]);
        let calls = 0, checksum = 0;
        const start = performance.now();
        for (let k = 0; k < n; ++k) {
            const copy = structuredClone(source);
            if (copy === source || copy.self !== copy || copy.first === shared ||
                copy.first !== copy.second || copy.first.value !== 'shared' ||
                !(copy.date instanceof Date) || copy.date === source.date ||
                copy.date.getTime() !== 1700000000123 ||
                !(copy.map instanceof Map) || copy.map === source.map || copy.map.size !== 2 ||
                copy.map.get(copy.first) !== copy || copy.map.get(copy) !== copy.first ||
                !(copy.buffer instanceof ArrayBuffer) || copy.buffer === buffer ||
                copy.buffer.byteLength !== 16 || !(copy.view instanceof Uint8Array) ||
                copy.view === source.view || copy.view.buffer !== copy.buffer ||
                copy.view.byteOffset !== 4 || copy.view.length !== 4)
                throw new Error('incorrect structuredClone graph at ' + k);
            const copiedBytes = new Uint8Array(copy.buffer);
            for (let i = 0; i < bytes.length; ++i) {
                if (copiedBytes[i] !== 10 + i || bytes[i] !== 10 + i)
                    throw new Error('incorrect structuredClone backing store at ' + k + ':' + i);
            }
            checksum += copy.view[0];
            copy.view[0] = 99;
            if (copiedBytes[4] !== 99 || source.view[0] !== 14 || buffer.byteLength !== 16)
                throw new Error('structuredClone backing store is not independent at ' + k);
            ++calls;
        }
        return JSON.stringify([performance.now() - start, calls, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, checksum = json.loads(result)
    if (calls != iterations or checksum != 14 * iterations or not page_ms >= 0
            or (iterations == 5000 and page_ms == 0)):
        raise RuntimeError(f'invalid structuredClone: {result}')
    return page_ms, elapsed


def structured_transfer(evaluate, iterations=128):
    script = '''(n => {
        const size = 1024 * 1024, offset = 7, length = size - 16;
        const buffer = new ArrayBuffer(size);
        new Uint8Array(buffer).fill(0xa5);
        const view = new Uint8Array(buffer, offset, length);
        const shared = {view};
        let source = {buffer, view, first: shared, second: shared};
        source.self = source;
        function mutate(graph, step) {
            const bytes = new Uint8Array(graph.buffer);
            bytes[0] = step & 255;
            bytes[size - 1] = (step + 17) & 255;
            graph.view[0] = (step + 37) & 255;
            graph.first.view[length - 1] = (step + 71) & 255;
        }
        function check(graph, step) {
            const bytes = new Uint8Array(graph.buffer);
            if (!(graph.buffer instanceof ArrayBuffer) || graph.buffer.byteLength !== size ||
                graph.self !== graph || graph.first !== graph.second ||
                graph.first.view !== graph.view || !(graph.view instanceof Uint8Array) ||
                graph.view.buffer !== graph.buffer || graph.view.byteOffset !== offset ||
                graph.view.length !== length || graph.view.byteLength !== length ||
                bytes[0] !== (step & 255) || bytes[size - 1] !== ((step + 17) & 255) ||
                graph.view[0] !== ((step + 37) & 255) ||
                bytes[offset] !== graph.view[0] ||
                graph.view[length - 1] !== ((step + 71) & 255) ||
                bytes[offset + length - 1] !== graph.view[length - 1] ||
                bytes[offset - 1] !== 0xa5 || bytes[offset + length] !== 0xa5)
                throw new Error('incorrect transfer graph or bytes at ' + step);
        }
        mutate(source, 0);
        check(source, 0);
        let calls = 0, detached = 0, checksum = 0;
        const start = performance.now();
        for (let k = 0; k < n; ++k) {
            const copy = structuredClone(source, {transfer: [source.buffer]});
            if (source.buffer.byteLength !== 0 || source.view.byteLength !== 0 ||
                source.view.length !== 0 || source.view.byteOffset !== 0)
                throw new Error('transfer did not detach source at ' + k);
            let rejected = false;
            try { new Uint8Array(source.buffer); }
            catch (error) {
                if (!(error instanceof TypeError)) throw error;
                rejected = true;
            }
            if (!rejected) throw new Error('transferred source is not detached at ' + k);
            ++detached;
            if (copy === source || copy.buffer === source.buffer ||
                copy.view === source.view || copy.first === source.first)
                throw new Error('transfer reused source graph identity at ' + k);
            check(copy, k);
            mutate(copy, k + 1);
            check(copy, k + 1);
            const bytes = new Uint8Array(copy.buffer);
            checksum += bytes[0] + bytes[size - 1] + copy.view[0] + copy.view[length - 1];
            source = copy;
            ++calls;
        }
        const elapsed = performance.now() - start;
        check(source, n);
        window.compareTransfer = source;
        return JSON.stringify([elapsed, calls, detached, source.buffer.byteLength, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, detached, size, checksum = json.loads(result)
    expected = sum((step + delta) & 255 for step in range(1, iterations + 1)
                   for delta in (0, 17, 37, 71))
    if (calls != iterations or detached != iterations or size != 1024 * 1024
            or checksum != expected or not page_ms >= 0):
        raise RuntimeError(f'invalid structuredClone transfer: {result}')
    return page_ms, elapsed


def worker_transfer(evaluate, iterations=64):
    script = '''(n => {
        window.workerTransferResult = 'pending';
        function check({buffer, view}, step) {
            const bytes = new Uint8Array(buffer);
            if (!(buffer instanceof ArrayBuffer) || bytes.length !== 1048576 ||
                !(view instanceof Uint8Array) || view.buffer !== buffer ||
                view.byteOffset !== 7 || view.length !== bytes.length - 16 ||
                bytes[0] !== 0xa5 || bytes[7] !== step || bytes[bytes.length - 1] !== 0xa5)
                throw new Error('incorrect worker transfer at step ' + step);
        }
        function send(target, graph) {
            target.postMessage(graph, [graph.buffer]);
            if (graph.buffer.byteLength || graph.view.byteLength || graph.view.byteOffset)
                throw new Error('worker transfer did not detach source');
        }
        const source = `${check}
            ${send}
            let rounds = 0;
            onmessage = ({data}) => {
                check(data, 2 * rounds + 1);
                ++data.view[0];
                send(self, data);
                if (++rounds === ${n}) postMessage('done');
            };
            postMessage('ready');`;
        const url = URL.createObjectURL(new Blob([source], {type: 'text/javascript'}));
        let worker, start, elapsed, rounds = 0;
        window.workerTransferCleanup = () => {
            if (worker) worker.terminate();
            URL.revokeObjectURL(url);
            delete window.workerTransferCleanup;
            delete window.workerTransferResult;
        };
        worker = new Worker(url);
        worker.onerror = e => { window.workerTransferResult = JSON.stringify(e.message); };
        worker.onmessageerror = () => { window.workerTransferResult = '"messageerror"'; };
        worker.onmessage = ({data}) => {
            if (window.workerTransferResult !== 'pending') return;
            try {
                if (data === 'ready') {
                    const buffer = new ArrayBuffer(1024 * 1024);
                    new Uint8Array(buffer).fill(0xa5);
                    const view = new Uint8Array(buffer, 7, buffer.byteLength - 16);
                    view[0] = 1;
                    start = performance.now();
                    send(worker, {buffer, view});
                } else if (data === 'done') {
                    // The final worker-side detachment check succeeded after the last reply.
                    window.workerTransferResult = JSON.stringify([elapsed, rounds]);
                } else {
                    ++rounds;
                    check(data, 2 * rounds);
                    if (rounds < n) {
                        ++data.view[0];
                        send(worker, data);
                    } else {
                        elapsed = performance.now() - start;
                        const bytes = new Uint8Array(data.buffer);
                        for (let i = 0; i < bytes.length; ++i)
                            if (bytes[i] !== (i === 7 ? 2 * n : 0xa5))
                                throw new Error('incorrect final byte at ' + i);
                    }
                }
            } catch (error) { window.workerTransferResult = JSON.stringify(String(error)); }
        };
        return 'started';
    })'''
    start = time.perf_counter()
    try:
        if evaluate(f'{script}({iterations})') != 'started':
            raise RuntimeError('worker transfer did not start')
        while time.perf_counter() - start < 15:
            result = evaluate('window.workerTransferResult')
            if result != 'pending':
                data = json.loads(result)
                if not isinstance(data, list) or data[1] != iterations or not data[0] >= 0:
                    raise RuntimeError(f'invalid worker transfer: {result}')
                break
            time.sleep(0.005)
        else:
            raise TimeoutError('worker transfer did not finish')
    finally:
        evaluate('window.workerTransferCleanup?.(); "cleared"')
    return data[0], (time.perf_counter() - start) * 1000


def indexed_db(evaluate, count=256, *, mode='cursor'):
    script = r'''((n, mode) => {
        const name = 'compare-idb-' + Math.random();
        function pattern(key, offset) {
            return (key * 17 + offset * 31 + (offset >> 8) * 13) & 255;
        }
        const payloads = ['names', 'index-names', 'metadata', 'index', 'writers', 'compound'].includes(mode) ? [] : Array.from({length: n}, (_, i) => {
            if (mode === 'cursor') return String(i).padEnd(8192, 'x');
            if (mode === 'values') {
                const items = [i, i * 3 + 1, 'item-' + i];
                return {index: i, items, nested: {label: 'row-' + i, alias: items}};
            }
            const buffer = new ArrayBuffer(65536);
            const bytes = new Uint8Array(buffer);
            for (let j = 0; j < bytes.length; ++j) bytes[j] = pattern(i, j);
            const view = new Uint8Array(buffer);
            return {index: i, buffer, view, alias: view, nested: {view}};
        });
        let db;
        window.cursorResult = 'pending';
        const fail = error => { window.cursorResult = String(error); };
        window.cleanupCursor = () => {
            window.cursorCleanup = 'pending';
            if (db) db.close();
            else opening.onsuccess = () => opening.result.close();
            const removal = indexedDB.deleteDatabase(name);
            removal.onerror = () => { window.cursorCleanup = String(removal.error); };
            removal.onsuccess = () => { window.cursorCleanup = 'deleted'; };
            delete window.runCursor;
            delete window.verifyPuts;
            delete window.cleanupCursor;
            return 'started';
        };
        const opening = indexedDB.open(name, 1);
        opening.onerror = () => fail(opening.error);
        if (mode === 'metadata') {
            opening.onupgradeneeded = () => {
                const store = opening.result.createObjectStore('items', {keyPath:'id', autoIncrement:true});
                store.createIndex('byTag', 'tag');
                store.createIndex('byCode', 'code', {unique:true});
            };
            opening.onsuccess = () => {
                db = opening.result;
                window.cursorResult = 'ready';
            };
            window.runCursor = () => {
                window.cursorResult = 'pending';
                let done = 0;
                const start = performance.now();
                function next() {
                    try {
                        const tx = db.transaction('items');
                        const store = tx.objectStore('items');
                        const names = store.indexNames;
                        const code = store.index('byCode'), tag = store.index('byTag');
                        if (store !== tx.objectStore('items') || store.transaction !== tx ||
                            store.keyPath !== 'id' || !store.autoIncrement || names.length !== 2 ||
                            names[0] !== 'byCode' || names[1] !== 'byTag' ||
                            code.keyPath !== 'code' || !code.unique || tag.keyPath !== 'tag' || tag.unique)
                            throw new Error('invalid store metadata at transaction ' + done);
                        tx.onabort = () => fail(tx.error || 'transaction aborted');
                        tx.oncomplete = () => {
                            if (++done < n) next();
                            else window.cursorResult = JSON.stringify([performance.now() - start, done]);
                        };
                    } catch (error) { fail(error); }
                }
                next();
                return 'started';
            };
            return 'started';
        }
        if (mode === 'names' || mode === 'index-names') {
            const indexNames = mode === 'index-names';
            const property = indexNames ? 'indexNames' : 'objectStoreNames';
            let store;
            // UTF-16 sorts the supplementary character before U+E000, unlike scalar order.
            const names = [];
            for (let i = 15; i >= 0; --i)
                for (const prefix of ['\ue000', '\ud83d\ude00', 'a', '\u754c'])
                    names.push(prefix + i);
            const expected = names.slice().sort();
            function check(list, wanted, phase) {
                if (list.length !== wanted.length)
                    throw new Error(phase + ': incorrect name count ' + list.length);
                for (let i = 0; i < wanted.length; ++i)
                    if (list[i] !== wanted[i])
                        throw new Error(phase + ': incorrect name at ' + i);
            }
            opening.onupgradeneeded = () => {
                try {
                    const schema = indexNames ? opening.result.createObjectStore('items') : opening.result;
                    const create = key => indexNames ? schema.createIndex(key, 'id') : schema.createObjectStore(key);
                    for (const key of names) create(key);
                    const before = schema[property];
                    check(before, expected, 'initial');
                    const extra = create('0-extra');
                    const added = schema[property];
                    const extended = expected.concat('0-extra').sort();
                    check(added, extended, 'create');
                    check(before, expected, 'snapshot before create');
                    const last = extended[extended.length - 1];
                    const reduced = extended.slice(0, -1);
                    if (indexNames) schema.deleteIndex(last);
                    else schema.deleteObjectStore(last);
                    const prior = schema[property];
                    check(prior, reduced, 'delete');
                    check(added, extended, 'snapshot before delete');
                    extra.name = last;
                    check(schema[property], expected, 'rename');
                    check(prior, reduced, 'snapshot before rename');
                } catch (error) { fail(error); }
            };
            opening.onsuccess = () => {
                db = opening.result;
                if (window.cursorResult !== 'pending') return;
                try {
                    if (indexNames) store = db.transaction('items').objectStore('items');
                    check(indexNames ? store.indexNames : db.objectStoreNames, expected, 'committed');
                    window.cursorResult = 'ready';
                } catch (error) { fail(error); }
            };
            window.runCursor = () => {
                let matches = 0;
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    const list = indexNames ? store.indexNames : db.objectStoreNames;
                    matches += list.length === 64 && list[i % 64] === expected[i % 64];
                }
                return JSON.stringify([performance.now() - start, matches]);
            };
            return 'started';
        }
        opening.onupgradeneeded = () => {
            if (mode === 'compound') {
                const store = opening.result.createObjectStore('records', {keyPath: 'id'});
                store.createIndex('byTagId', ['tag', 'id']);
                return;
            }
            const store = opening.result.createObjectStore('records');
            if (mode === 'index') {
                store.createIndex('byTag', 'tag');
                // Insert the smallest primary key for each tag last.
                for (let i = n - 1; i >= 0; --i) store.add({tag: i % (n / 4)}, i + 1);
            } else if (mode !== 'put')
                payloads.forEach((payload, i) => store.add({payload}, i));
        };
        opening.onsuccess = () => {
            db = opening.result;
            window.cursorResult = 'ready';
        };
        window.verifyPuts = () => {
            window.cursorResult = 'pending';
            // Mutate the sources only after the write transaction has completed.
            for (const value of payloads) new Uint8Array(value.buffer).fill(0);
            const tx = db.transaction('records');
            tx.onabort = () => fail(tx.error || 'put verification aborted');
            const store = tx.objectStore('records');
            if (mode === 'compound') {
                const keys = store.index('byTagId').getAllKeys(), rows = store.getAll();
                tx.oncomplete = () => {
                    try {
                        const ordered = keys.result, values = rows.result;
                        if (ordered.length !== n || values.length !== n) return fail('wrong compound count');
                        let offset = 0;
                        for (let tag = 0; tag < 16; ++tag) {
                            for (let id = tag; id < n; id += 16) {
                                if (ordered[offset++] !== id) return fail('wrong index order at id ' + id);
                                const row = values[id];
                                if (row.id !== id || row.tag !== tag || row.value !== id * 3)
                                    return fail('wrong stored record at id ' + id);
                            }
                        }
                        window.cursorResult = JSON.stringify([offset, values.length]);
                    } catch (error) { fail(error); }
                };
                return 'started';
            }
            const request = store.openCursor();
            let seen = 0, finished = false;
            tx.oncomplete = () => {
                if (!finished || seen !== n) fail('incorrect stored record count');
                else window.cursorResult = JSON.stringify([seen, seen * 65536]);
            };
            request.onsuccess = () => {
                try {
                    const cursor = request.result;
                    if (cursor === null) {
                        finished = true;
                        return;
                    }
                    const value = cursor.value, source = payloads[seen];
                    if (seen >= n || cursor.key !== seen || cursor.primaryKey !== seen ||
                        value.index !== seen || value === source ||
                        !(value.buffer instanceof ArrayBuffer) || value.buffer === source.buffer ||
                        value.buffer.byteLength !== 65536 ||
                        !(value.view instanceof Uint8Array) || value.view === source.view ||
                        value.view.buffer !== value.buffer || value.view.byteOffset !== 0 ||
                        value.view.length !== 65536 || value.alias !== value.view ||
                        value.nested.view !== value.view)
                        throw new Error('incorrect stored put graph at key ' + seen);
                    const bytes = new Uint8Array(value.buffer);
                    for (let j = 0; j < bytes.length; ++j)
                        if (bytes[j] !== pattern(seen, j))
                            throw new Error('incorrect stored put byte at ' + seen + ':' + j);
                    ++seen;
                    cursor.continue();
                } catch (error) {
                    fail(error);
                    tx.onabort = () => {};
                    tx.abort();
                }
            };
            return 'started';
        };
        window.runCursor = () => {
            window.cursorResult = 'pending';
            const start = performance.now();
            if (mode === 'writers') {
                let completed = 0;
                for (let i = 0; i < n; ++i) {
                    const writer = db.transaction('records', 'readwrite');
                    writer.onabort = () => fail(writer.error || 'writer aborted');
                    writer.oncomplete = () => {
                        if (window.cursorResult !== 'pending') return;
                        if (i !== completed) return fail(`expected writer ${completed}, got ${i}`);
                        if (++completed === n)
                            window.cursorResult = JSON.stringify([performance.now() - start, completed]);
                    };
                }
                return 'started';
            }
            const writing = mode === 'put' || mode === 'compound';
            const tx = db.transaction('records', writing ? 'readwrite' : 'readonly');
            const store = tx.objectStore('records');
            tx.onabort = () => fail(tx.error || 'cursor transaction aborted');
            if (writing) {
                let completed = 0;
                tx.onerror = () => fail(tx.error || 'put error');
                tx.oncomplete = () => {
                    if (window.cursorResult !== 'pending') return;
                    window.cursorResult = JSON.stringify([performance.now() - start, completed]);
                };
                function put(id) {
                    const request = mode === 'compound' ? store.put({id, tag: id % 16, value: id * 3}) : store.put(payloads[id], id);
                    request.onsuccess = () => {
                        if (request.result !== id) {
                            fail('incorrect put result at key ' + id);
                            tx.onabort = () => {};
                            tx.abort();
                            return;
                        }
                        if (++completed < n && mode === 'put') put(completed);
                    };
                }
                if (mode === 'compound') {
                    for (let id = 0; id < n; ++id) put(id);
                } else put(0);
                return 'started';
            }
            if (mode === 'index') {
                const index = store.index('byTag');
                let completed = 0;
                tx.oncomplete = () => {
                    window.cursorResult = JSON.stringify([performance.now() - start, completed]);
                };
                function next() {
                    const tag = completed % (n / 4);
                    const miss = completed >= 3 * n / 4;
                    const request = index.getKey(miss ? tag + n / 4 : tag);
                    request.onsuccess = () => {
                        if (request.result !== (miss ? undefined : tag + 1)) {
                            fail('incorrect index getKey result at call ' + completed);
                            tx.onabort = () => {};
                            tx.abort();
                            return;
                        }
                        if (++completed < n) next();
                    };
                }
                next();
                return 'started';
            }
            if (mode === 'keys' || mode === 'values') {
                const keys = mode === 'keys';
                // Detect reuse even across nonconsecutive reads without retaining old batches.
                const seen = keys ? null : new WeakSet();
                let completed = 0;
                tx.oncomplete = () => {
                    window.cursorResult = JSON.stringify([performance.now() - start, completed]);
                };
                function next() {
                    const request = keys ? store.getAllKeys() : store.getAll();
                    request.onsuccess = () => {
                        try {
                            const rows = request.result;
                            if (!Array.isArray(rows) || rows.length !== n)
                                throw new Error('incorrect ' + mode + ' count at call ' + completed);
                            if (keys) {
                                for (let i = 0; i < n; ++i)
                                    if (rows[i] !== i)
                                        throw new Error('incorrect getAllKeys key at ' + completed + ':' + i);
                            } else {
                                if (rows !== request.result || seen.has(rows))
                                    throw new Error('incorrect getAll identity at call ' + completed);
                                seen.add(rows);
                                for (let i = 0; i < n; ++i) {
                                    const row = rows[i], value = row.payload;
                                    const {index, items, nested} = value;
                                    if (index !== i || nested.label !== 'row-' + i ||
                                        !Array.isArray(items) || items.length !== 3 ||
                                        items[0] !== i || items[1] !== i * 3 + 1 ||
                                        items[2] !== 'item-' + i || nested.alias !== items ||
                                        value === payloads[i] || nested === payloads[i].nested ||
                                        items === payloads[i].items)
                                        throw new Error('incorrect getAll value at ' + completed + ':' + i);
                                    for (const object of [row, value, nested, items]) {
                                        if (seen.has(object))
                                            throw new Error('reused getAll object at ' + completed + ':' + i);
                                        seen.add(object);
                                    }
                                }
                            }
                            if (++completed < (keys ? 64 : 32)) next();
                        } catch (error) {
                            fail(error);
                            tx.onabort = () => {};
                            tx.abort();
                        }
                    };
                }
                next();
                return 'started';
            }
            function walk(keys) {
                const request = keys ? store.openKeyCursor() : store.openCursor(null, 'prev');
                let seen = 0, first, previous;
                request.onsuccess = event => {
                    try {
                        const cursor = request.result;
                        if (event.target !== request)
                            throw new Error('incorrect cursor request');
                        if (seen === n) {
                            if (cursor !== null) throw new Error('missing null cursor result');
                            if (keys) walk(false);
                            else window.cursorResult = JSON.stringify([performance.now() - start, seen]);
                            return;
                        }
                        const expected = keys ? seen : n - 1 - seen;
                        if (!seen) first = cursor;
                        if (!cursor || cursor !== first || cursor.request !== request ||
                            cursor.source !== store || cursor.direction !== (keys ? 'next' : 'prev') ||
                            cursor.key !== expected || cursor.primaryKey !== expected)
                            throw new Error('incorrect cursor at key ' + expected);
                        if (keys) {
                            if ('value' in cursor) throw new Error('key cursor exposed value');
                        } else {
                            const value = cursor.value;
                            if (value === previous || value !== cursor.value || value.payload !== payloads[expected])
                                throw new Error('incorrect cursor value at key ' + expected);
                            previous = value;
                        }
                        ++seen;
                        cursor.continue();
                    } catch (error) { fail(error); }
                };
            }
            walk(true);
            return 'started';
        };
        return 'started';
    })'''

    def run(expression, phase, status='window.cursorResult'):
        if evaluate(expression) != 'started':
            raise RuntimeError(f'IndexedDB {phase} did not start')
        deadline = time.perf_counter() + 30
        while time.perf_counter() < deadline:
            result = evaluate(status)
            if result != 'pending':
                return result
            time.sleep(0.005)
        raise TimeoutError(f'IndexedDB {phase} timed out')

    try:
        result = run(f'{script}({count}, {json.dumps(mode)})', 'setup')
        if result != 'ready':
            raise RuntimeError(f'IndexedDB setup failed: {result}')
        phase = {'cursor': 'cursor walks', 'put': 'puts', 'keys': 'key reads', 'index': 'index key reads',
                 'values': 'value reads', 'names': 'store name reads', 'index-names': 'index name reads',
                 'metadata': 'metadata reads', 'compound': 'compound index puts',
                 'writers': 'queued writers'}[mode]
        start = time.perf_counter()
        result = evaluate('window.runCursor()') if mode in ('names', 'index-names') else run('window.runCursor()', phase)
        elapsed = (time.perf_counter() - start) * 1000
        if not result.startswith('['):
            raise RuntimeError(f'IndexedDB {phase} failed: {result}')
        page_ms, seen = json.loads(result)
        if seen != {'keys': 64, 'values': 32}.get(mode, count) or not page_ms >= 0:
            raise RuntimeError(f'invalid IndexedDB {phase}: {result}')
        if mode in ('put', 'compound'):
            result = run('window.verifyPuts()', 'put verification')
            expected = [count, count * 65536] if mode == 'put' else [count, count]
            if not result.startswith('[') or json.loads(result) != expected:
                raise RuntimeError(f'IndexedDB put verification failed: {result}')
        return page_ms, elapsed
    finally:
        result = run('window.cleanupCursor()', 'cleanup', 'window.cursorCleanup')
        evaluate('delete window.cursorResult; delete window.cursorCleanup')
        if result != 'deleted':
            raise RuntimeError(f'IndexedDB cleanup failed: {result}')


def empty_responses(evaluate, iterations=2000):
    script = '''(n => {
        let checksum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const response = new Response(null, {status: 200 + (i % 2)});
            if (response.body !== null || response.bodyUsed || !response.ok ||
                response.status !== 200 + (i % 2))
                throw new Error('incorrect empty response at ' + i);
            checksum += response.status;
        }
        return JSON.stringify([performance.now() - start, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, checksum = json.loads(result)
    if checksum != 200 * iterations + iterations // 2 or not page_ms >= 0:
        raise RuntimeError(f'invalid Response batch: {result}')
    return page_ms, elapsed


def response_read(evaluate, chunks=1024):
    script = '''(n => {
        window.responseReadResult = 'pending';
        (async () => {
            const size = 8192, offset = 7;
            function pattern(k, i) {
                return (k * 17 + (k >> 8) * 29 + i * 31 + (i >> 8) * 13) & 255;
            }
            // Build and enqueue in JS, outside the consumption timer. The guards
            // make accidentally copying a whole backing buffer fail validation.
            const stream = new ReadableStream({start(controller) {
                for (let k = 0; k < n; ++k) {
                    const buffer = new Uint8Array(size + 16);
                    buffer.fill(0xa5);
                    const view = buffer.subarray(offset, offset + size);
                    for (let i = 0; i < size; ++i) view[i] = pattern(k, i);
                    controller.enqueue(view);
                }
                controller.close();
            }});
            const response = new Response(stream);
            if (response.bodyUsed || response.body !== stream)
                throw new Error('incorrect initial Response stream body');
            const start = performance.now();
            const buffer = await response.arrayBuffer();
            const elapsed = performance.now() - start;
            if (!(buffer instanceof ArrayBuffer) || buffer.byteLength !== n * size ||
                !response.bodyUsed)
                throw new Error('incorrect consumed Response buffer or bodyUsed');
            const bytes = new Uint8Array(buffer);
            let verified = 0;
            for (let k = 0; k < n; ++k) {
                for (let i = 0; i < size; ++i) {
                    if (bytes[k * size + i] !== pattern(k, i))
                        throw new Error('incorrect Response byte at ' + k + ':' + i);
                    ++verified;
                }
            }
            window.responseReadResult = JSON.stringify([elapsed, n, bytes.length, verified]);
        })().catch(error => { window.responseReadResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({chunks})') != 'started':
        raise RuntimeError('Response stream consumption did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.responseReadResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 4 or not data[0] >= 0
                    or (chunks == 1024 and data[0] == 0)
                    or data[1:] != [chunks, chunks * 8192, chunks * 8192]):
                raise RuntimeError(f'invalid Response stream consumption: {result}')
            evaluate('delete window.responseReadResult')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'Response did not consume {chunks} chunks')


def hyperlinks(evaluate, iterations=8192):
    script = '''(count => {
        const links = [document.createElement('a'), document.createElement('area')];
        const base = document.head.appendChild(document.createElement('base'));
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const dir = i % 512 < 256 ? '/first/' : '/second/';
            const item = 'item' + Math.floor(i / 256);
            if (i % 256 === 0) {
                base.href = 'https://example.org' + dir;
                for (const link of links) link.href = item + '?q=42#frag';
            }
            const link = links[i % 2];
            if (link.href !== 'https://example.org' + dir + item + '?q=42#frag' ||
                link.pathname !== dir + item || link.search !== '?q=42' || link.hash !== '#frag')
                throw Error('stale hyperlink at ' + i + ': ' + link.href);
        }
        const elapsed = performance.now() - start;
        base.remove();
        return elapsed;
    })'''
    start = time.perf_counter()
    page = float(evaluate(f'{script}({iterations})'))
    elapsed = (time.perf_counter() - start) * 1000
    if not page >= 0:
        raise RuntimeError('invalid hyperlink duration')
    return page, elapsed


def reflected_urls(evaluate, iterations=8192):
    script = '''(count => {
        const expected = ['https://one.test/a/item?q=1#old', 'https://two.test/b/item?q=1#old',
                          'https://one.test/a/next?x=2#new', 'https://two.test/b/next?x=2#new'];
        let elapsed = 0;
        for (const [tag, key] of [['q', 'cite'], ['blockquote', 'cite'], ['link', 'href'], ['input', 'src']]) {
            const doc = document.implementation.createHTMLDocument('');
            const base = doc.head.appendChild(doc.createElement('base'));
            const el = doc.body.appendChild(doc.createElement(tag));
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                const state = Math.floor(i / 256) % 4;
                if (i % 256 === 0) base.href = state % 2 ? 'https://two.test/b/' : 'https://one.test/a/';
                if (i % 512 === 0) el.setAttribute(key, state < 2 ? 'item?q=1#old' : 'next?x=2#new');
                if (el[key] !== expected[state]) throw Error(tag + '.' + key + ' at ' + i + ': ' + el[key]);
            }
            elapsed += performance.now() - start;
        }
        return elapsed;
    })'''
    start = time.perf_counter()
    page = float(evaluate(f'{script}({iterations})'))
    elapsed = (time.perf_counter() - start) * 1000
    if not page >= 0:
        raise RuntimeError('invalid reflected URL duration')
    return page, elapsed


def urls(evaluate, iterations=2000):
    script = '''(n => {
        let calls = 0, checksum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const path = '/items/' + i + '/detail';
            const query = '?item=' + i + '&next=' + (i + 1);
            const fragment = '#section-' + i;
            const address = 'http://example.com' + path + query + fragment;
            const url = new URL(address);
            const href = url.href, pathname = url.pathname;
            const search = url.search, hash = url.hash;
            if (href !== address || pathname !== path || search !== query || hash !== fragment)
                throw new Error('incorrect URL fields at ' + i);
            checksum += href.length + pathname.length + search.length + hash.length;
            ++calls;
        }
        return JSON.stringify([performance.now() - start, calls, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, checksum = json.loads(result)
    expected = sum(len(field) for i in range(iterations) for field in (
        f'http://example.com/items/{i}/detail?item={i}&next={i + 1}#section-{i}',
        f'/items/{i}/detail', f'?item={i}&next={i + 1}', f'#section-{i}'))
    if (calls != iterations or checksum != expected or not page_ms >= 0
            or (iterations == 2000 and page_ms == 0)):
        raise RuntimeError(f'invalid URL batch: {result}')
    return page_ms, elapsed


def text_joins(evaluate, warmup=False, *, normalize=False):
    size = 64 if warmup else 2048
    start = time.perf_counter()
    result = evaluate(r'''((size, normalize) => {
        const root = document.createDocumentFragment();
        for (let i = 0; i < size; ++i) {
            root.appendChild(new Text('ab\ud83d'));
            root.appendChild(new Text('\ude00cd'));
        }
        if (normalize) {
            const first = root.firstChild;
            const start = performance.now();
            root.normalize();
            const elapsed = performance.now() - start;
            return JSON.stringify([elapsed, root.childNodes.length,
                first === root.firstChild && first.data === 'ab😀cd'.repeat(size)]);
        }
        const range = document.createRange();
        range.selectNodeContents(root);
        const start = performance.now();
        const values = [root.textContent, root.lastChild.wholeText, range.toString()];
        const elapsed = performance.now() - start;
        const expected = 'ab😀cd'.repeat(size);
        return JSON.stringify([elapsed, root.childNodes.length, values.every(v => v === expected)]);
    })(''' + str(size) + ',' + json.dumps(normalize) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, children, valid = json.loads(result)
    if not valid or children != (1 if normalize else size * 2) or not page_ms >= 0:
        raise RuntimeError(f'invalid joined text: {result}')
    return page_ms, elapsed


def text_replace(evaluate, warmup=False, *, unpaired=False):
    count = 32 if warmup else (16384 if unpaired else 512)
    chunk = 'x\ud800yz' if unpaired else 'é🍐漢'
    start = time.perf_counter()
    result = evaluate('''((count, chunk) => {
        const tail = chunk.repeat(4096);
        const text = new Text('abcde' + tail);
        const range = new Range();
        range.setStart(text, 4);
        range.setEnd(text, text.length);
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            text.replaceData(1, 2, i % 2 ? 'bc' : 'xy');
            if (text.substringData(1, 2) !== (i % 2 ? 'bc' : 'xy')) throw Error('wrong edit');
        }
        return JSON.stringify([performance.now() - start, text.data === 'abcde' + tail &&
            range.startOffset === 4 && range.endOffset === tail.length + 5]);
    })(''' + str(count) + ',' + json.dumps(chunk) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, valid = json.loads(result)
    if not valid or not page_ms >= 0:
        raise RuntimeError(f'invalid text replacement: {result}')
    return page_ms, elapsed


def text_append(evaluate, warmup=False):
    count = 64 if warmup else 8192
    start = time.perf_counter()
    result = evaluate('''(count => {
        const text = new Text('開始😀');
        const chunks = ['a', '😀', '漢字', 'abc'];
        const offsets = [1, 3, 5, 8];
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            text.appendData(chunks[i % 4]);
            if (text.length !== 4 + 8 * Math.floor(i / 4) + offsets[i % 4])
                throw Error('incorrect code-unit count at ' + i);
        }
        return JSON.stringify([performance.now() - start,
            text.data === '開始😀' + 'a😀漢字abc'.repeat(count / 4)]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, correct = json.loads(result)
    if not correct or not page_ms >= 0:
        raise RuntimeError(f'invalid text append: {result}')
    return page_ms, elapsed


def normalize_runs(evaluate, warmup=False):
    size = 64 if warmup else 2048
    start = time.perf_counter()
    result = evaluate('''(size => {
        const root = document.createDocumentFragment();
        for (let i = 0; i < size; ++i) root.append('a', 'b', document.createElement('br'));
        const range = document.createRange();
        range.selectNodeContents(root);
        const start = performance.now();
        root.normalize();
        const elapsed = performance.now() - start;
        return JSON.stringify([elapsed, root.childNodes.length, root.textContent === 'ab'.repeat(size),
            range.startContainer === root && range.startOffset === 0 &&
            range.endContainer === root && range.endOffset === 2 * size]);
    })(''' + str(size) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, children, text, endpoints = json.loads(result)
    if not text or not endpoints or children != 2 * size or not page_ms >= 0:
        raise RuntimeError(f'invalid normalized runs: {result}')
    return page_ms, elapsed


def normalize_history(evaluate, warmup=False):
    size = 32 if warmup else 2048
    start = time.perf_counter()
    result = evaluate('''(size => {
        const root = document.createDocumentFragment();
        const parts = Array.from({length: size}, (_, i) => String.fromCharCode(65 + i % 26).repeat(64));
        for (const part of parts) root.append(part);
        const head = root.firstChild;
        const observer = new MutationObserver(() => {});
        observer.observe(head, {characterDataOldValue: true});
        const start = performance.now();
        root.normalize();
        const elapsed = performance.now() - start;
        const records = observer.takeRecords();
        observer.disconnect();
        const text = parts.join('');
        if (root.firstChild !== head || head.nextSibling || head.data !== text || records.length !== size - 1)
            throw Error('incorrect normalized text or mutation count');
        // Keep records live, but materialize their strings only after sampling RSS.
        window.checkHistory = () => {
            head.data = 'changed';
            return records.every((r, i) => r.target === head && r.type === 'characterData' &&
                r.oldValue === text.slice(0, (i + 1) * 64));
        };
        return String(elapsed);
    })(''' + str(size) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    if not float(result) >= 0:
        raise RuntimeError(f'invalid normalize time: {result}')
    return float(result), elapsed


def text_splits(evaluate, warmup=False, *, interior=False):
    size, count = (32, 16) if warmup else (16384, 256)
    start = time.perf_counter()
    result = evaluate('''((size, count, interior) => {
        const root = document.createDocumentFragment();
        for (let i = 0; i < size; ++i) root.append(new Text('x'));
        let text = root.appendChild(new Text('😀'));
        const end = interior ? root.appendChild(document.createComment('end')) : null;
        const range = new Range();
        range.setStart(root, size + 1);
        range.collapse(true);
        const start = performance.now();
        for (let i = 0; i < count; ++i) text = text.splitText(0);
        const elapsed = performance.now() - start;
        if (text.data !== '😀' || text.parentNode !== root || text.nextSibling !== end ||
            root.lastChild !== (end || text) || !range.collapsed || range.startContainer !== root)
            throw Error('unexpected split tail or range');
        let node = text.previousSibling;
        for (let i = 0; i < count + size; ++i, node = node.previousSibling) {
            if (!node || node.nodeType !== 3 || node.data !== (i < count ? '' : 'x'))
                throw Error('unexpected split sibling ' + i);
        }
        return JSON.stringify([elapsed, node === null, root.childNodes.length, range.startOffset]);
    })(''' + f'{size},{count},{json.dumps(interior)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, complete, children, offset = json.loads(result)
    expected = size + count + 1
    if not complete or children != expected + interior or offset != expected or not page_ms >= 0:
        raise RuntimeError(f'invalid text split: {result}')
    return page_ms, elapsed


def html_serialization(evaluate, warmup=False):
    size, passes = (8, 2) if warmup else (256, 16)
    script = '''((size, passes) => {
        const root = document.createElement('div');
        const paragraph = 'Some ordinary text with café and 中文. '.repeat(28);
        const body = `<p>${paragraph}</p>`.repeat(size);
        for (let i = 0; i < size; ++i)
            root.appendChild(document.createElement('p')).textContent = paragraph;
        const tail = root.appendChild(document.createTextNode(''));
        const start = performance.now();
        for (let i = 0; i < passes; ++i) {
            tail.data = '<&>' + i;
            if (root.innerHTML !== body + '&lt;&amp;&gt;' + i) throw Error('wrong markup at ' + i);
        }
        return JSON.stringify([performance.now() - start, root.childNodes.length]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({size}, {passes})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, children = json.loads(result)
    if children != size + 1 or not page_ms >= 0:
        raise RuntimeError(f'invalid HTML serialization batch: {result}')
    return page_ms, elapsed


def xml_serialization(evaluate, warmup=False):
    size, passes = (128, 2) if warmup else (4096, 8)
    script = '''((size, passes) => {
        const doc = document.implementation.createDocument(null, 'r');
        const root = doc.documentElement;
        const serialize = new XMLSerializer();
        const body = '<n a="x">some &amp; text</n>'.repeat(size);
        const template = doc.createElement('n');
        template.setAttribute('a', 'x');
        template.textContent = 'some & text';
        for (let i = 0; i < size; ++i) root.appendChild(template.cloneNode(true));
        let checked = 0, units = 0;
        const start = performance.now();
        for (let i = 0; i < passes; ++i) {
            root.setAttribute('i', i);
            const result = serialize.serializeToString(doc);
            if (result !== `<r i="${i}">${body}</r>`)
                throw Error('incorrect XML serialization at ' + i + ': ' + result.slice(0, 120));
            ++checked;
            units += result.length;
        }
        return JSON.stringify([performance.now() - start, checked, units]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({size}, {passes})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, checked, units = json.loads(result)
    body = '<n a="x">some &amp; text</n>' * size
    expected = sum(len(f'<r i="{i}">{body}</r>') for i in range(passes))
    if checked != passes or units != expected or not page_ms >= 0:
        raise RuntimeError(f'invalid XML serialization batch: {result}')
    return page_ms, elapsed


def query_appends(evaluate, count=2048):
    script = '''(n => {
        const url = new URL('https://example.org/?seed=a%20b&x=~#end');
        const params = url.searchParams;
        const start = performance.now();
        for (let i = 0; i < n; ++i) params.append('k ' + (i % 8), i + '+&');
        const href = url.href;
        const elapsed = performance.now() - start;
        const expected = 'https://example.org/?seed=a+b&x=%7E' +
            Array.from({length: n}, (_, i) => '&k+' + (i % 8) + '=' + i + '%2B%26').join('') + '#end';
        if (href !== expected || params.size !== n + 2) throw Error('incorrect appended query');
        return JSON.stringify([elapsed, params.size]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, size = json.loads(result)
    if size != count + 2 or not page_ms >= 0:
        raise RuntimeError(f'invalid query append result: {result}')
    return page_ms, elapsed


def query_sorts(evaluate, warmup=False, *, mutate=False):
    count = 50 if warmup else 500
    script = '''((n, mutate) => {
        const prefix = 'common'.repeat(12);
        const tail = Array.from({length: 255}, (_, i) =>
            prefix + String(i >> 1).padStart(3, '0') + '=' + i).join('&');
        const base = 'https://example.org/path?';
        const url = new URL(base + 'a=seed&' + tail + '#end');
        const params = url.searchParams;
        function check(value) {
            const query = 'a=' + value + '&' + tail;
            if (params.size !== 256 || String(params) !== query ||
                url.search !== '?' + query || url.href !== base + query + '#end')
                throw Error('incorrect sorted query');
        }
        params.sort();
        check('seed');
        let length = 0, edits = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            if (mutate && i % 5 !== 4) {
                params.delete('a');
                params.append('a', i + ' ~');
                ++edits;
            }
            params.sort();
            length += url.pathname.length;
        }
        const elapsed = performance.now() - start;
        check(mutate ? (n - 2) + '+%7E' : 'seed');
        return JSON.stringify([elapsed, length, edits]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({count}, {json.dumps(mutate)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, length, edits = json.loads(result)
    if length != 5 * count or edits != (4 * count // 5 if mutate else 0) or not page_ms >= 0:
        raise RuntimeError(f'invalid query sort result: {result}')
    return page_ms, elapsed


def inline_offsets(evaluate, warmup=False):
    count = 32 if warmup else 1024
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'position:relative;font:16px/20px monospace;width:150px';
            host.innerHTML = '<span>' + 'x<br>'.repeat(255) + '<b>last</b></span>';
            const span = host.firstChild, leaf = span.lastChild;
            if (span.getClientRects().length < 256) throw Error('expected split inline');
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                const inset = (i & 128) ? 17 : 3;
                if (i % 128 === 0) host.style.paddingLeft = inset + 'px';
                if (leaf.offsetParent !== host || leaf.offsetLeft !== inset || leaf.offsetTop < 5090)
                    throw Error('wrong inline offset ' + [leaf.offsetLeft, leaf.offsetTop, i]);
            }
            return String(performance.now() - start);
        } finally { host.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def rect_lists(evaluate, warmup=False, *, full=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''((count, full) => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'position:absolute;left:23px;top:31px;width:37px;font:16px/24px monospace';
            host.innerHTML = '<span>' + '<i style="display:inline-block;width:31px;height:8px"></i>'.repeat(count) + '</span>';
            const span = host.firstChild, range = document.createRange();
            range.selectNode(span);
            const saved = span.getClientRects(), top = saved[0].y;
            if (saved.length !== count || saved.item(count) !== null || saved[0] !== saved.item(0))
                throw Error('invalid list bounds or identity');
            saved[0].x = -17;
            const start = performance.now();
            for (let i = 0; i < 4; ++i) {
                const list = (i % 2 ? range : span).getClientRects();
                if (list.length !== count || list[0].x !== 23 || list[count - 1].y !== top + 24 * (count - 1))
                    throw Error('wrong geometry for list ' + i + ': ' + list.length);
                if (full) {
                    for (let j = 0; j < count; ++j) {
                        const rect = list[j];
                        if (rect.width !== 31 || rect.y !== top + 24 * j) throw Error('wrong line ' + j);
                    }
                }
            }
            const elapsed = performance.now() - start;
            host.style.display = 'none';
            if (range.getClientRects().length || span.getClientRects().length || saved[0].x !== -17)
                throw Error('invalid hidden geometry or retained snapshot');
            for (let i = 1; i < count; ++i)
                if (saved[i].width !== 31 || saved[i].y !== top + 24 * i) throw Error('stale line ' + i);
            return String(elapsed);
        } finally { host.remove(); }
    })(''' + str(count) + ', ' + json.dumps(full) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def inline_wrap(evaluate, warmup=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'font:16px/20px monospace;width:500px';
            host.innerHTML = '<em>' + '<span>xxxx</span> '.repeat(count) + '</em>';
            const words = host.firstChild.children;
            const first = words[0], middle = words[count / 2], last = words[count - 1];
            const box = first.getBoundingClientRect();
            const step = words[1].getBoundingClientRect().left - box.left;
            if (!(step > box.width && box.width > 0 && words.length === count)) throw Error('word spacing');
            let elapsed = 0;
            for (const columns of [1, 8, 1, 8]) {
                const width = step * columns - (step - box.width) / 2;
                const start = performance.now();
                host.style.width = width + 'px';
                const height = host.offsetHeight;
                elapsed += performance.now() - start;
                if (height !== count / columns * 20) throw Error('wrong line count: ' + height);
                for (const [word, index] of [[first, 0], [middle, count / 2], [last, count - 1]]) {
                    const rects = Array.from(word.getClientRects()).filter(r => r.width > 0);
                    if (rects.length !== 1 || Math.abs(rects[0].width - box.width) > 0.1 ||
                        Math.abs(rects[0].top - box.top - Math.floor(index / columns) * 20) > 0.1)
                        throw Error('wrong word position at ' + index);
                }
            }
            return String(elapsed);
        } finally { host.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def text_layout(evaluate, warmup=False, *, change=False):
    lines = 32 if warmup else 1024
    start = time.perf_counter()
    result = evaluate(r'''((lines, change) => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'width:500px;position:relative;white-space:pre;font:16px/20px Arial,sans-serif';
            const node = host.appendChild(document.createTextNode(''));
            // A trailing marker measures the last line without keeping a live Range on the text.
            const marker = host.appendChild(document.createElement('span'));
            marker.style.cssText = 'display:inline-block;width:1px;height:1px';
            const endings = ['job 00000 : iiiiii', 'job 00000 : WWWWWW'];
            const widths = endings.map(text => {
                node.data = text;
                return marker.offsetLeft;
            });
            if (!(widths[1] > widths[0] && widths[0] > 0)) throw Error('indistinguishable line widths');
            const prefix = 'job 00000 : ok\n'.repeat(lines - 1);
            const values = endings.map(text => prefix + text);
            node.data = values[0];
            if (host.offsetHeight !== lines * 20 || marker.offsetLeft !== widths[0]) throw Error('initial layout');
            const start = performance.now();
            for (let i = 1; i <= 15; ++i) {
                const which = change ? i % 2 : 0;
                node.data = values[which];
                if (host.offsetHeight !== lines * 20 || marker.offsetLeft !== widths[which])
                    throw Error('stale layout at write ' + i);
            }
            const elapsed = performance.now() - start;
            if (host.firstChild !== node || node.data !== values[change ? 1 : 0]) throw Error('lost text');
            return String(elapsed);
        } finally { host.remove(); }
    })(''' + str(lines) + ', ' + json.dumps(change) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def row_reflow(evaluate, warmup=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate(r'''(count => {
        const begin = performance.now();
        const host = document.body.appendChild(document.createElement('div'));
        const marker = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'width:520px;white-space:pre;font:16px/20px monospace';
            const values = ['job 0042: queued', 'job 0042:\nready!'];
            for (let i = 0; i < count; ++i) {
                const row = host.appendChild(document.createElement('div'));
                row.textContent = i === 0 || i === count - 1 ? values[0] : `job ${i}: queued`;
            }
            const built = performance.now();
            const top = host.getBoundingClientRect().top, last = host.lastElementChild;
            const laidOut = performance.now();
            let elapsed = 0;
            for (const row of [host.firstElementChild, last]) {
                if (host.offsetHeight !== 20 * count || marker.getBoundingClientRect().top !== top + 20 * count)
                    throw Error('incorrect initial row geometry');
                const text = row.firstChild;
                const start = performance.now();
                for (let i = 1; i <= 15; ++i) {
                    text.data = values[i % 2];
                    if (host.offsetHeight !== 20 * (count + i % 2)) throw Error('stale height at ' + i);
                }
                elapsed += performance.now() - start;
                if (row.firstChild !== text || text.data !== values[1] || row.offsetHeight !== 40 ||
                    last.getBoundingClientRect().top !== top + 20 * (row === last ? count - 1 : count) ||
                    marker.getBoundingClientRect().top !== top + 20 * (count + 1))
                    throw Error('incorrect placement after row edits');
                text.data = values[0];
            }
            return JSON.stringify([elapsed, built - begin, laidOut - built]);
        } finally { host.remove(); marker.remove(); }
    })(''' + str(count) + ')')
    trip = (time.perf_counter() - start) * 1000
    edits, construction, layout = json.loads(result)
    if min(edits, construction, layout) < 0 or (not warmup and not edits > 0):
        raise RuntimeError(f'invalid row reflow timings: {result}')
    return edits, trip, construction, layout


def offset_sizes(evaluate, warmup=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'position:relative;width:200px;transform:scale(1.5)';
            host.innerHTML = '<div>'.repeat(96) + '<div id="leaf"></div>' + '</div>'.repeat(96);
            const leaf = host.querySelector('#leaf');
            leaf.style.cssText = 'width:50%;height:23px;padding:3px 5px;border:2px solid';
            if (leaf.offsetParent !== host) throw Error('missing offset parent');
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                const wide = (i & 128) !== 0;
                if (i % 128 === 0) host.style.width = wide ? '302px' : '194px';
                if (leaf.offsetWidth !== (wide ? 165 : 111) || leaf.offsetHeight !== 33)
                    throw Error('stale offset size at ' + i);
            }
            return String(performance.now() - start);
        } finally { host.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def layout_reads(evaluate, warmup=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'position:absolute;left:7px;top:11px;width:180px';
            host.innerHTML = '<div style="width:50%;height:29px"></div>';
            const child = host.firstChild, live = getComputedStyle(child);
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                const wide = (i & 128) !== 0;
                if (i % 128 === 0) host.style.width = wide ? '274px' : '186px';
                const expected = wide ? 137 : 93;
                if (live.width !== expected + 'px' || child.offsetWidth !== expected ||
                    child.getBoundingClientRect().right !== expected + 7)
                    throw Error('stale style or geometry at ' + i);
            }
            return String(performance.now() - start);
        } finally { host.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def scroll_reads(evaluate, warmup=False, move=False):
    count = 64 if warmup else (1024 if move else 8192)
    start = time.perf_counter()
    result = evaluate('''((count, move) => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.innerHTML = '<div style="overflow:auto;height:10px;width:10px"><div style="height:90px"></div></div>'.repeat(2048);
            const first = host.firstChild, last = host.lastChild;
            first.scrollTop = 17;
            last.scrollTop = 39;
            if (last.scrollTop !== 39) throw Error('missing scroll node');
            const start = performance.now();
            for (let i = 0; i < count; i++) {
                const expected = move ? (i % 2 ? 23 : 49) : 39;
                if (move) last.scrollTop = expected;
                if (last.scrollTop !== expected) throw Error('wrong offset at ' + i);
            }
            const elapsed = performance.now() - start;
            last.scrollTop = 24;
            if (last.scrollTop !== 24 || first.scrollTop !== 17) throw Error('stale offset');
            const extra = host.insertBefore(first.cloneNode(true), first);
            if (extra.scrollTop !== 0 || first.scrollTop !== 17 || last.scrollTop !== 24)
                throw Error('stale node after insertion');
            return String(elapsed);
        } finally { host.remove(); }
    })(''' + str(count) + ',' + json.dumps(move) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def connect_subtree(evaluate, warmup=False, *, policy=False, replace=False):
    if policy:
        evaluate('''(() => {
            const probe = document.createElement('span');
            probe.setAttribute('nonce', 'fixture');
            document.body.appendChild(probe);
            if (probe.getAttribute('nonce') !== '' || probe.nonce !== 'fixture')
                throw Error('header policy did not hide the nonce');
            probe.remove();
            return 'ready';
        })()''')
    count = 128 if warmup else 16384
    evaluate('''(count => {
        const root = window.subtree = document.createElement('section');
        root.innerHTML = '<i></i>'.repeat(count);
        if (root.childElementCount !== count || root.lastChild.isConnected)
            throw Error('invalid detached subtree');
        return 'ready';
    })(''' + str(count) + ')')
    start = time.perf_counter()
    result = evaluate('''(replace => {
        const root = window.subtree;
        const host = document.body;
        if (replace && host.firstChild) host.replaceChildren();
        const start = performance.now();
        if (replace) host.replaceChildren(root);
        else host.appendChild(root);
        const elapsed = performance.now() - start;
        if (root.parentNode !== host || !root.firstChild.isConnected || !root.lastChild.isConnected)
            throw Error('incomplete insertion');
        return JSON.stringify([elapsed, root.childElementCount]);
    })(''' + json.dumps(replace) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page, actual = json.loads(result)
    if actual != count:
        raise RuntimeError(f'wrong connected subtree size: {actual}')
    if warmup:
        evaluate('window.subtree.remove(); delete window.subtree')
    return page, elapsed


def document_order(evaluate, warmup=False, *, case):
    count = 128 if warmup else (16384 if case == 'edges' else 65536)
    start = time.perf_counter()
    result = evaluate('''(([kind, n]) => {
        const root = document.createElement('div'), nodes = [];
        const width = kind === 'edges' ? n + 4096 : 4096;
        for (let i = 0; i < width; ++i)
            nodes.push(root.appendChild(document.createTextNode('x')));
        window.orderFixture = nodes;
        let sum = 0;
        if (kind === 'edges') {
            const r = document.createRange();
            r.setStart(root, 1);
            r.setEnd(root, width - 1);
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                const index = i & 1 ? width - 2 - (i >> 1) : 1 + (i >> 1);
                root.removeChild(nodes[index]);
                const end = r.endOffset;
                if (end !== width - 2 - i) throw Error('wrong end at ' + i);
                sum += end;
            }
            const ms = performance.now() - start;
            if (r.startContainer !== root || r.startOffset !== 1 || r.endContainer !== root ||
                root.childNodes.length !== width - n) throw Error('wrong live range or length');
            let child = root.firstChild;
            for (let i = 0; i < width; ++i) {
                if ((i > 0 && i <= n/2) || (i >= width - 1 - n/2 && i < width - 1)) {
                    if (nodes[i].parentNode !== null) throw Error('still attached');
                } else {
                    if (child !== nodes[i]) throw Error('wrong survivor');
                    child = child.nextSibling;
                }
            }
            return JSON.stringify([ms, sum]);
        }
        const gap = kind === 'cluster' ? 2 : 1536;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const a = 1024 + ((i * 73) & 1023), b = a + gap + (i & 7);
            const pos = nodes[i & 1 ? b : a].compareDocumentPosition(nodes[i & 1 ? a : b]);
            if (pos !== (i & 1 ? 2 : 4)) throw Error('wrong order at ' + i);
            sum += pos * (i + 1);
        }
        const ms = performance.now() - start;
        root.insertBefore(nodes[1024 + gap], nodes[1024]);
        if (nodes[1024].compareDocumentPosition(nodes[1024 + gap]) !== 2) throw Error('stale order');
        return JSON.stringify([ms, sum]);
    })(''' + json.dumps([case, count]) + ')')
    host = (time.perf_counter() - start) * 1000
    ms, checksum = json.loads(result)
    expected = count * (count + 8189) // 2 if case == 'edges' else count * (3 * count + 2) // 2
    if checksum != expected or not ms >= 0 or (not warmup and not ms > 0):
        raise RuntimeError(f'invalid {case}: {result}, expected {expected}')
    if not warmup:
        print(f'{case}: {ms} ms, checksum {checksum}')
    return ms, host


def sibling_order(evaluate, warmup=False):
    count = 16 if warmup else 2048
    evaluate('''(() => {
        let parent = document.createElement('div');
        for (let i = 0; i < 126; ++i)
            parent = parent.appendChild(document.createElement('div'));
        window.siblings = Array.from({length: 7}, () => parent.appendChild(document.createElement('i')));
        return 'ready';
    })()''')
    start = time.perf_counter()
    result = evaluate('''(count => {
        const [, a, b, , d] = window.siblings;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const other = i % 2 ? b : d;
            if (a.compareDocumentPosition(other) !== Node.DOCUMENT_POSITION_FOLLOWING ||
                other.compareDocumentPosition(a) !== Node.DOCUMENT_POSITION_PRECEDING)
                throw Error('wrong sibling order at ' + i);
        }
        const elapsed = performance.now() - start;
        a.before(d);
        if (a.compareDocumentPosition(d) !== Node.DOCUMENT_POSITION_PRECEDING)
            throw Error('stale sibling order after move');
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def receiver_pairs(evaluate, warmup=False):
    count = 10_000 if warmup else 250_000
    start = time.perf_counter()
    result = evaluate('''(count => {
        const nodes = [document.createTextNode('ab'), document.createComment('abcde')];
        const getter = Object.getOwnPropertyDescriptor(Node.prototype, 'nodeType').get;
        let rejected = false;
        try { getter.call({}); } catch (e) { rejected = e instanceof TypeError; }
        if (!rejected) throw Error('accepted an invalid receiver');
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const k = i & 1;
            if (nodes[k].nodeType !== (k ? 8 : 3)) throw Error('wrong receiver at ' + i);
        }
        const elapsed = performance.now() - start;
        if (getter.call(document) !== 9 || getter.call(nodes[0]) !== 3 || getter.call(nodes[1]) !== 8)
            throw Error('wrong receiver after switching targets');
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def receiver_pool(evaluate, warmup=False):
    size, passes = (256, 4) if warmup else (8192, 32)
    start = time.perf_counter()
    result = evaluate('''((size, passes) => {
        const parents = [], children = [];
        for (let i = 0; i < size; ++i) {
            const parent = document.createElement('div');
            const child = document.createTextNode(String(i));
            parent.appendChild(child);
            parents.push(parent);
            children.push(child);
        }
        const start = performance.now();
        let matches = 0;
        for (let j = 0; j < passes; ++j) {
            for (let i = 0; i < size; ++i) {
                if (parents[i].firstChild === children[i]) ++matches;
            }
        }
        const elapsed = performance.now() - start;
        parents[0].appendChild(children[size - 1]);
        if (parents[size - 1].firstChild !== null || parents[0].lastChild !== children[size - 1])
            throw Error('stale identity after moving a child');
        window.receiverPool = [parents, children];
        return JSON.stringify([elapsed, matches]);
    })(''' + f'{size}, {passes})')
    host_ms = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != size * passes or not page_ms >= 0:
        raise RuntimeError(f'incorrect firstChild identity: {result}')
    return page_ms, host_ms


def id_queries(evaluate, warmup=False, scoped=False, duplicate=False):
    count = 16 if warmup else 512
    evaluate('''(() => {
        const root = document.querySelector('main');
        root.textContent = '';
        function add(id) {
            const node = root.appendChild(document.createElement('div'));
            node.id = id;
            return node;
        }
        for (let i = 0; i < 3000; ++i) add('row' + i);
        window.idTargets = [add('target'), add('a'), add('b'), add('b')];
        return 'ready';
    })()''')
    start = time.perf_counter()
    result = evaluate('''((count, scoped, duplicate) => {
        const [target, a, b, tail] = window.idTargets;
        const scope = scoped ? target.parentNode : document;
        if (duplicate) {
            const outside = document.createElement('div');
            outside.id = 'target';
            document.body.prepend(outside);
            if (scope.querySelector('#target') !== target) throw Error('wrong scoped duplicate');
            outside.remove();
            scope.appendChild(outside);
            if (scope.querySelector('#target') !== target) throw Error('wrong initial order');
        }
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            tail.id = i % 2 ? 'b' : 'a';
            if (scope.querySelector('#target') !== target || scope.querySelector('#absent') !== null)
                throw Error('wrong ID result at ' + i);
        }
        const elapsed = performance.now() - start;
        const all = document.querySelectorAll('#a, #b');
        if (all.length !== 3 || all[0] !== a || all[1] !== b || all[2] !== tail)
            throw Error('wrong duplicate order');
        b.before(tail);
        if (document.querySelector('#b') !== tail) throw Error('stale first duplicate');
        if (duplicate) {
            const first = b.appendChild(document.createElement('i'));
            const second = tail.appendChild(document.createElement('i'));
            if (scope.querySelector('#b > i') !== second) throw Error('wrong child match');
            tail.before(b);
            const matches = scope.querySelectorAll('#b i');
            if (matches.length !== 2 || matches[0] !== first || matches[1] !== second)
                throw Error('stale descendant order');
        }
        if (scoped) {
            document.body.prepend(b);
            if (scope.querySelector('#b') !== tail || target.querySelector('#target') !== null)
                throw Error('match outside scope');
            b.remove();
        }
        return String(elapsed);
    })(''' + str(count) + ',' + json.dumps(scoped) + ',' + json.dumps(duplicate) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def scoped_controls(evaluate, warmup=False, clean=False):
    count = 32 if warmup else 2048
    evaluate('''(() => {
        const root = document.querySelector('main');
        const make = tag => document.createElement(tag);
        const outer = make('form'), field = make('fieldset'), inner = make('form');
        const tags = 'input, select, textarea, button';
        const [input, select, text, button] = tags.split(', ').map(make);
        inner.append(input, select, text, button);
        field.append(inner);
        outer.append(field);
        const pad = make('aside'), a = make('i'), b = make('i'), tail = make('i');
        for (let i = 0; i < 8192; ++i) pad.appendChild(make('span'));
        a.id = 'a'; b.id = 'b'; tail.id = 'b';
        root.replaceChildren(outer, pad, a, b, tail);
        const snapshot = outer.querySelectorAll(tags);
        if (document.getElementById('b') !== b || button.form !== inner)
            throw Error('wrong initial order or owner');
        window.readControls = (n, clean) => {
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                if (!clean) tail.id = i % 2 ? 'b' : 'a';
                const list = outer.querySelectorAll(tags);
                if (list.length !== 4 || list[0] !== input || list[1] !== select ||
                    list[2] !== text || list[3] !== button)
                    throw Error('wrong scoped controls at ' + i);
            }
            return String(performance.now() - start);
        };
        window.checkControls = () => {
            const both = document.querySelectorAll('#b');
            if (both.length !== 2 || both[0] !== b || both[1] !== tail)
                throw Error('wrong duplicate order');
            b.before(tail);
            outer.prepend(button);
            const moved = outer.querySelectorAll(tags);
            if (document.getElementById('b') !== tail || document.querySelector('#b') !== tail ||
                both[0] !== b || both[1] !== tail || moved === snapshot || snapshot.length !== 4 ||
                snapshot[3] !== button || moved.length !== 4 || moved[0] !== button ||
                moved[1] !== input || moved[2] !== select || moved[3] !== text ||
                button.form !== outer || input.form !== inner || select.form !== inner || text.form !== inner)
                throw Error('stale order, snapshot or form owner');
            root.replaceChildren();
            delete window.readControls;
            delete window.checkControls;
            return 'checked';
        };
        return 'ready';
    })()''')
    script = f'window.readControls({count}, {json.dumps(clean)})'
    start = time.perf_counter()
    result = evaluate(script)
    host_ms = (time.perf_counter() - start) * 1000
    if evaluate('window.checkControls()') != 'checked' or not float(result) >= 0:
        raise RuntimeError(f'invalid scoped controls: {result}')
    return float(result), host_ms


def direct_children(evaluate, warmup=False, wide=False):
    pairs = 16 if warmup else 256
    evaluate('''(wide => {
        const root = document.createElement('main');
        const first = document.createElement('button'), last = document.createElement('button');
        first.className = last.className = 'hit';
        root.appendChild(first);
        // Same preorder and element types: 32 chains of 128 divs or 4,096 siblings.
        for (let i = 0; i < 32; ++i) {
            let parent = root;
            for (let j = 0; j < 128; ++j)
                parent = (wide ? root : parent).appendChild(document.createElement('div'));
        }
        root.appendChild(last);
        if (root.childElementCount !== (wide ? 4098 : 34) || root.querySelectorAll('*').length !== 4098)
            throw Error('wrong direct-child fixture');
        const byClass = ':scope > .hit', byTag = ':scope > button';
        const snapshot = root.querySelectorAll(byClass), tags = root.querySelectorAll(byTag);
        function check(list) {
            if (list.length !== 2 || list[0] !== first || list[1] !== last)
                throw Error('wrong direct-child identities');
        }
        check(snapshot);
        check(tags);
        window.readDirect = pairs => {
            const start = performance.now();
            for (let i = 0; i < pairs; ++i) {
                check(root.querySelectorAll(byClass));
                check(root.querySelectorAll(byTag));
            }
            return String(performance.now() - start);
        };
        window.checkDirect = () => {
            first.nextElementSibling.appendChild(first);
            for (const selector of [byClass, byTag]) {
                const moved = root.querySelectorAll(selector);
                if (moved.length !== 1 || moved[0] !== last || root.querySelector(selector) !== last)
                    throw Error('nested button matched as a direct child');
            }
            check(snapshot);
            check(tags);
            delete window.readDirect;
            delete window.checkDirect;
            return 'checked';
        };
        return 'ready';
    })(''' + json.dumps(wide) + ')')
    script = f'window.readDirect({pairs})'
    start = time.perf_counter()
    result = evaluate(script)
    host_ms = (time.perf_counter() - start) * 1000
    if evaluate('window.checkDirect()') != 'checked' or not float(result) >= 0:
        raise RuntimeError(f'invalid direct-child queries: {result}')
    return float(result), host_ms


def dirty_branches(evaluate, warmup=False, depth=128):
    count = 4 if warmup else 64
    evaluate('''(depth => {
        const root = document.querySelector('main');
        root.textContent = '';
        function branch(n) {
            let node = root;
            while (n--) node = node.appendChild(document.createElement('div'));
            return node;
        }
        function box(height) {
            const child = document.createElement('div');
            child.style.height = height + 'px';
            return child;
        }
        const a = branch(depth), b = branch(depth + 7);
        const left = [box(17), box(18)], right = [box(31), box(33)];
        a.appendChild(left[1]);
        b.appendChild(right[1]);
        if (root.offsetHeight !== 51) throw Error('wrong initial geometry');
        window.branches = { root, a, b, left, right };
        return 'ready';
    })(''' + str(depth) + ')')
    start = time.perf_counter()
    result = evaluate('''(count => {
        const { root, a, b, left, right } = window.branches;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const k = i % 2;
            // Alternate which branch becomes dirty first, before forcing layout.
            if (k) {
                a.removeChild(left[0]);
                b.removeChild(right[0]);
            } else {
                b.removeChild(right[1]);
                a.removeChild(left[1]);
            }
            a.appendChild(left[k]);
            b.appendChild(right[k]);
            if (root.offsetHeight !== 48 + 3 * k || a.offsetHeight !== 17 + k ||
                b.offsetHeight !== 31 + 2 * k) throw Error('stale geometry at ' + i);
        }
        return String(performance.now() - start);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def child_counts(evaluate, warmup=False):
    count = 8 if warmup else 512
    evaluate('''(() => {
        const root = window.countRoot = document.createDocumentFragment();
        for (let i = 0; i < 2048; ++i) {
            root.appendChild(document.createElement('span'));
            root.appendChild(document.createTextNode('x'));
        }
        if (root.childElementCount !== 2048) throw Error('wrong initial count');
        return 'ready';
    })()''')
    start = time.perf_counter()
    result = evaluate('''(count => {
        const root = window.countRoot;
        const extra = document.createElement('b');
        const comment = document.createComment('');
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const child = i % 2 ? extra : comment;
            root.appendChild(child);
            if (root.childElementCount !== 2048 + i % 2) throw Error('wrong count after append');
            root.removeChild(child);
            if (root.childElementCount !== 2048) throw Error('wrong count after removal');
        }
        return String(performance.now() - start);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def named_spans(evaluate, warmup=False):
    count = 128 if warmup else 32768
    start = time.perf_counter()
    result = evaluate('''(count => {
        const root = window.heldSpans = document.createElement('div');
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const span = document.createElement('span');
            span.setAttribute('name', i % 2 ? 'a' : 'b');
            root.appendChild(span);
        }
        const elapsed = performance.now() - start;
        if (root.childElementCount !== count || root.firstChild.getAttribute('name') !== 'b' ||
            root.lastChild.getAttribute('name') !== 'a') throw Error('wrong retained spans');
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def animation_replacement(evaluate, warmup=False):
    count = 64 if warmup else 4096
    start = time.perf_counter()
    evaluate('''(count => {
        window.replacementResult = 'pending';
        const target = document.body.appendChild(document.createElement('div'));
        const items = Array.from({length: count}, (_, i) => {
            const a = target.animate({opacity: [0, 1]}, {duration: 1000, fill: 'both'});
            a.finish();
            if (i % 16 === 0) a.persist();
            return a;
        });
        const start = performance.now();
        requestAnimationFrame(() => {
            const elapsed = performance.now() - start;
            const live = target.getAnimations();
            const expected = items.filter((_, i) => i % 16 === 0 || i === count - 1);
            const valid = live.length === expected.length && live.every((a, i) => a === expected[i]) &&
                items.every((a, i) => a.replaceState ===
                    (i % 16 === 0 ? 'persisted' : i === count - 1 ? 'active' : 'removed'));
            target.remove();
            window.replacementResult = JSON.stringify([elapsed, valid]);
        });
        return 'started';
    })(''' + str(count) + ')')
    while time.perf_counter() - start < 30:
        result = evaluate('window.replacementResult')
        if result != 'pending':
            elapsed, valid = json.loads(result)
            if not valid or not elapsed >= 0:
                raise RuntimeError(f'invalid animation replacement: {result}')
            return elapsed, (time.perf_counter() - start) * 1000
        time.sleep(0.005)
    raise TimeoutError('animation replacement did not reach the next frame')


def animation_samples(evaluate, warmup=False, sparse=False):
    count = 16 if warmup else 512
    start = time.perf_counter()
    result = evaluate('''((count, sparse) => {
        const target = document.body.appendChild(document.createElement('div'));
        const intervals = sparse ? 8192 : 512;
        const duration = intervals * 2;
        const frames = Array.from({length: intervals + 1}, (_, i) => ({opacity: (i % 16) / 16}));
        if (sparse) {
            frames[0].marginLeft = '1px';
            frames[intervals].marginLeft = (duration + 1) + 'px';
            frames[0].marginTop = (duration + 1) + 'px';
            frames[intervals].marginTop = '1px';
        }
        const effect = new KeyframeEffect(target, frames, {duration, fill:'both'});
        const animation = new Animation(effect, document.timeline);
        try {
            animation.currentTime = 0;
            const style = getComputedStyle(target);
            if (+style.opacity !== 0) throw Error('initial sample missing');
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                const index = i * 73 % intervals;
                animation.currentTime = 2 * index + 1;
                const expected = ((index % 16) + ((index + 1) % 16)) / 32;
                if (+style.opacity !== expected) throw Error('wrong opacity at ' + index + ': ' + style.opacity);
                if (sparse && (style.marginLeft !== (2 * index + 2) + 'px' ||
                               style.marginTop !== (duration - 2 * index) + 'px'))
                    throw Error('wrong sparse margins at ' + index);
            }
            return String(performance.now() - start);
        } finally { animation.cancel(); target.remove(); }
    })(''' + str(count) + ',' + json.dumps(sparse) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def animation_steps(evaluate, warmup=False):
    count = 32 if warmup else 2048
    start = time.perf_counter()
    result = evaluate('''(count => {
        const target = document.body.appendChild(document.createElement('div'));
        const animation = target.animate({opacity: [0, 1]},
            {duration: 2048, easing: 'steps(64, end)'});
        try {
            animation.pause();
            animation.currentTime = 0;
            const style = getComputedStyle(target);
            if (+style.opacity !== 0) throw Error('initial sample missing');
            const start = performance.now();
            for (let i = 0; i < count; ++i) {
                // Sample inside each step, away from rounded timeline boundaries.
                animation.currentTime = i + 0.5;
                if (!(Math.abs(animation.currentTime - i - 0.5) < 0.05) ||
                    +style.opacity !== Math.floor(i / 32) / 64)
                    throw Error('stale clock or stepped opacity at ' + i);
            }
            return String(performance.now() - start);
        } finally { animation.cancel(); target.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def animation_cancels(evaluate, warmup=False):
    count = 32 if warmup else 2048
    start = time.perf_counter()
    result = evaluate('''(count => {
        const group = Array.from({length:count}, (_, i) => {
            const a = new Animation(new KeyframeEffect(null, [], 2000));
            a.currentTime = 19 + i % 71;
            if (a.playState !== 'paused') throw Error('missing paused state');
            return a;
        });
        const start = performance.now();
        for (const a of group) a.cancel();
        const elapsed = performance.now() - start;
        for (const a of group) {
            if (a.playState !== 'idle' || a.currentTime !== null || a.pending)
                throw Error('cancel failed');
        }
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def animation_seeks(evaluate, warmup=False):
    count = 32 if warmup else 2048
    start = time.perf_counter()
    result = evaluate('''(count => {
        const group = Array.from({length:count}, () =>
            new Animation(new KeyframeEffect(null, [], 2000)));
        const start = performance.now();
        for (let j = 0; j < 4; j++) {
            for (let i = 0; i < count; i++) group[i].currentTime = 11 + j * 100 + i % 89;
        }
        const elapsed = performance.now() - start;
        for (let i = 0; i < count; i++) {
            const a = group[i];
            if (a.currentTime !== 311 + i % 89 || a.playState !== 'paused' || a.pending ||
                a.effect.getComputedTiming().localTime !== a.currentTime) throw Error('bad seek at ' + i);
            a.cancel();
        }
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def scroll_pairs(evaluate, warmup=False):
    count = 64 if warmup else 1024
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        try {
            host.innerHTML = '<div style="overflow:auto;height:40px;width:80px"><div style="height:240px"></div></div>'.repeat(2);
            const [a,b] = host.children;
            if (b.scrollHeight !== 240) throw Error('missing scroll area');
            const start = performance.now();
            for (let i = 0; i < count; i++) {
                const x = 11 + i % 7, y = 53 + i % 17;
                a.scrollTop = x;
                b.scrollTop = y;
                if (a.scrollTop !== x || b.scrollTop !== y) throw Error('wrong offset at ' + i);
            }
            return String(performance.now() - start);
        } finally { host.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def scroll_offsets(evaluate, warmup=False):
    count = 64 if warmup else 1024
    start = time.perf_counter()
    result = evaluate('''(count => {
        const box = document.body.appendChild(document.createElement('div'));
        box.style.cssText = 'width:100px;height:100px;overflow:scroll';
        box.innerHTML = '<div style="width:500px;height:500px"></div>';
        try {
            if (box.scrollHeight !== 500) throw Error('missing scroll area');
            const start = performance.now();
            for (let i = 0; i < count; i++) {
                const left = 17 + i % 13, top = 31 + i % 9;
                box.scrollTo({left, top, behavior: 'instant'});
                if (box.scrollLeft !== left || box.scrollTop !== top)
                    throw Error('wrong scroll position at ' + i);
            }
            return String(performance.now() - start);
        } finally { box.remove(); }
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def frame_size(evaluate, iterations=8192):
    start = time.perf_counter()
    result = evaluate('''(n => {
        const frame = document.querySelector('iframe');
        const viewport = frame.contentWindow.visualViewport;
        let sum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const width = 213 + ((i >> 9) & 1);
            if (i % 512 === 0) frame.width = width;
            const w = viewport.width, h = viewport.height;
            if (w !== width || h !== 145) throw Error(`stale frame at ${i}: ${w}x${h}`);
            sum += w + h;
        }
        return JSON.stringify([performance.now() - start, sum]);
    })''' + f'({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, total = json.loads(result)
    if total != iterations * 358.5 or not page_ms >= 0:
        raise RuntimeError(f'invalid frame size reads: {result}')
    return page_ms, elapsed


def frame_count(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        let total = 0;
        const start = performance.now();
        for (let i = 0; i < 100000; ++i) total += window.length;
        const elapsed = performance.now() - start;
        document.querySelector('iframe').remove();
        return JSON.stringify([elapsed, total, window.length]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, total, remaining = json.loads(result)
    if total != 1600000 or remaining != 15 or not page_ms >= 0:
        raise RuntimeError(f'invalid frame count: {result}')
    return page_ms, elapsed


def window_names(evaluate, iterations=100):
    # Keep DOM creation and the expected identities outside both timers.
    result = evaluate('''(() => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('window names requires an empty main');
        const names = [], rows = [];
        const changed = 'compare-window-renamed';
        if (changed in window) throw new Error('window name already exists: ' + changed);
        for (let i = 0; i < 100; ++i) {
            const name = 'compare-window-' + i;
            if (name in window) throw new Error('window name already exists: ' + name);
            const row = document.createElement('div');
            row.id = name;
            root.appendChild(row);
            names.push(name);
            rows.push(row);
        }
        window.compareWindowNames = n => {
            let reads = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                for (let i = 0; i < names.length; ++i) {
                    if (window[names[i]] !== rows[i])
                        throw new Error('incorrect window named identity at ' + k + ':' + i);
                    ++reads;
                }
            }
            const elapsed = performance.now() - start;
            rows[0].id = changed;
            if (window[names[0]] !== undefined || window[changed] !== rows[0])
                throw new Error('window names did not update after ID change');
            for (let i = 1; i < names.length; ++i) {
                if (window[names[i]] !== rows[i])
                    throw new Error('incorrect window named identity after ID change at ' + i);
            }
            rows[0].remove();
            rows[1].remove();
            if (window[changed] !== undefined || window[names[0]] !== undefined ||
                window[names[1]] !== undefined)
                throw new Error('window names did not update after removal');
            for (let i = 2; i < names.length; ++i) {
                if (window[names[i]] !== rows[i])
                    throw new Error('incorrect window named identity after removal at ' + i);
            }
            return JSON.stringify([elapsed, names.length, reads]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'window names setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareWindowNames({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, reads = json.loads(result)
    # 10,000 reads can finish within one coarse browser clock tick.
    if count != 100 or reads != 100 * iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid window named reads: {result}')
    return page_ms, elapsed


def fragment_ids(evaluate, iterations=10000):
    # Construct the detached tree and expected identities outside both timers.
    result = evaluate('''(() => {
        const fragment = document.createDocumentFragment();
        const names = [], rows = [];
        for (let i = 0; i < 1000; ++i) {
            const name = 'compare-fragment-' + i;
            const row = document.createElement('div');
            row.id = name;
            fragment.appendChild(row);
            names.push(name);
            rows.push(row);
            if (row.parentNode !== fragment || row.isConnected || document.getElementById(name) !== null)
                throw new Error('fragment element is not detached at ' + i);
        }
        if (new Set(rows).size !== 1000 || fragment.childNodes.length !== 1000 ||
            fragment.parentNode !== null || fragment.isConnected)
            throw new Error('incorrect detached fragment setup');
        window.compareFragmentIds = n => {
            let reads = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                const i = k % names.length;
                if (fragment.getElementById(names[i]) !== rows[i])
                    throw new Error('incorrect fragment ID identity at ' + k + ':' + i);
                ++reads;
            }
            const elapsed = performance.now() - start;
            const duplicate = document.createElement('div');
            duplicate.id = names[999];
            fragment.appendChild(duplicate);
            if (fragment.getElementById(names[999]) !== rows[999])
                throw new Error('fragment duplicate did not preserve first identity');
            fragment.insertBefore(duplicate, rows[0]);
            if (fragment.getElementById(names[999]) !== duplicate)
                throw new Error('fragment duplicate did not follow reorder');
            fragment.appendChild(duplicate);
            if (fragment.getElementById(names[999]) !== rows[999])
                throw new Error('fragment duplicate did not follow second reorder');
            rows[999].remove();
            if (fragment.getElementById(names[999]) !== duplicate)
                throw new Error('fragment duplicate did not follow first removal');
            duplicate.remove();
            if (fragment.getElementById(names[999]) !== null)
                throw new Error('fragment retained removed ID');
            const changed = 'compare-fragment-renamed';
            rows[0].id = changed;
            if (fragment.getElementById(names[0]) !== null || fragment.getElementById(changed) !== rows[0])
                throw new Error('fragment ID did not follow property mutation');
            rows[0].removeAttribute('id');
            if (fragment.getElementById(changed) !== null || fragment.getElementById('') !== null)
                throw new Error('fragment ID did not follow attribute removal');
            rows[0].setAttribute('id', names[0]);
            for (let i = 0; i < names.length; ++i) {
                if (fragment.getElementById(names[i]) !== (i === 999 ? null : rows[i]) ||
                    document.getElementById(names[i]) !== null)
                    throw new Error('incorrect fragment ID identity after mutations at ' + i);
            }
            return JSON.stringify([elapsed, rows.length, reads]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'fragment IDs setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareFragmentIds({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, reads = json.loads(result)
    # 10,000 reads can finish within one coarse browser clock tick.
    if count != 1000 or reads != iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid fragment ID reads: {result}')
    return page_ms, elapsed


def closest(evaluate, iterations=4096, *, by_id=False):
    result = evaluate('''(byId => {
        const property = byId ? 'id' : 'className';
        const primary = byId ? '#hit' : '.hit';
        const alternate = byId ? '#other' : '.other';
        const root = document.createElement('div');
        root[property] = 'hit';
        let deep = root;
        for (let i = 0; i < 129; ++i) {
            deep = deep.appendChild(document.createElement('div'));
            deep[property] = byId ? 'row' + i : 'row';
        }
        const next = root.firstChild, shallow = next.firstChild;
        window.compareClosest = n => {
            let calls = 0;
            function batch(hit, other) {
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    if (shallow.closest(primary) !== hit || deep.closest(primary) !== hit ||
                        shallow.closest(alternate) !== other || deep.closest(alternate) !== other)
                        throw new Error('incorrect closest identity at call group ' + calls);
                    calls += 4;
                }
                return performance.now() - start;
            }
            const first = batch(root, null);
            root[property] = 'row';
            next[property] = 'other';
            return JSON.stringify([first + batch(null, next), calls]);
        };
        return 'ready';
    })(''' + json.dumps(by_id) + ')')
    if result != 'ready':
        raise RuntimeError(f'closest setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareClosest({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls = json.loads(result)
    if calls != 8 * iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid closest batch: {result}')
    return page_ms, elapsed


def selectors(evaluate, iterations=4000):
    # Keep the tiny detached DOM, strings and expected identities outside both timers.
    result = evaluate('''(() => {
        const root = document.createElement('section');
        root.className = 'selector-root';
        const list = document.createElement('ul');
        list.setAttribute('data-group', 'tiny');
        root.appendChild(list);
        const rows = [], leaves = [];
        for (const key of ['alpha', 'beta']) {
            const row = document.createElement('li');
            row.className = 'item';
            row.setAttribute('data-key', key);
            row.setAttribute('data-role', 'entry selected');
            const leaf = document.createElement('span');
            row.appendChild(leaf);
            list.appendChild(row);
            rows.push(row);
            leaves.push(leaf);
        }
        if (root.parentNode !== null || root.isConnected || rows.some(row => row.isConnected))
            throw new Error('selector tree is not detached');
        const [a, b] = rows;
        const queries = [
            'section.selector-root > ul[data-group="tiny"] > li.item[data-key^="a"]:not(.disabled)',
            'ul[data-group="tiny"] > li.item[data-key$="beta"]:not([hidden])',
            'section.selector-root li.item[data-role~="entry"]:nth-child(odd):not(.disabled)',
            'ul[data-group="tiny"] > li.item[data-role~="entry"]:nth-child(2n):not([hidden])'
        ];
        const expected = [a, b, a, b];
        function checkAll(wanted) {
            let checks = 0;
            for (let i = 0; i < queries.length; ++i) {
                if (root.querySelector(queries[i]) !== wanted[i])
                    throw new Error('incorrect selector query identity after mutation at ' + i);
                ++checks;
                for (let j = 0; j < rows.length; ++j) {
                    const match = rows[j].parentNode === list && rows[j] === wanted[i];
                    if (rows[j].matches(queries[i]) !== match ||
                        leaves[j].closest(queries[i]) !== (match ? rows[j] : null))
                        throw new Error('incorrect selector matches/closest after mutation at ' + i + ':' + j);
                    checks += 2;
                }
            }
            return checks;
        }
        checkAll(expected);
        window.compareSelectors = n => {
            let calls = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                const i = k % queries.length, target = expected[i];
                const j = i % 2, other = rows[1 - j];
                if (root.querySelector(queries[i]) !== target ||
                    target.matches(queries[i]) !== true || other.matches(queries[i]) !== false ||
                    leaves[j].closest(queries[i]) !== target)
                    throw new Error('incorrect selector identity at ' + k);
                calls += 4;
            }
            const elapsed = performance.now() - start;
            a.className = 'item disabled';
            let checks = checkAll([null, b, null, b]);
            a.className = 'item';
            list.insertBefore(b, a);
            checks += checkAll([a, b, b, a]);
            b.remove();
            checks += checkAll([a, null, a, null]);
            return JSON.stringify([elapsed, queries.length, calls, checks]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'selector setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareSelectors({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, calls, checks = json.loads(result)
    if count != 4 or calls != 4 * iterations or checks != 60 or not page_ms >= 0:
        raise RuntimeError(f'invalid selector batch: {result}')
    return page_ms, elapsed


def live_tags(evaluate, iterations=20000):
    if iterations <= 0 or iterations % 8:
        raise ValueError('each quarter needs an equal number of both tags')
    # Build one detached root and explicit expected identities outside both timers.
    result = evaluate('''(() => {
        const root = document.createElement('i');
        const a = document.createElement('i'), b = document.createElement('b');
        const c = document.createElement('i'), d = document.createElement('b');
        const e = document.createElement('i');
        root.appendChild(a);
        root.appendChild(b);
        root.appendChild(c);
        a.appendChild(d);
        if (root.parentNode !== null || root.isConnected || a.isConnected)
            throw new Error('live tag tree is not detached');
        const tags = ['i', 'b'];
        const prior = tags.map(tag => root.getElementsByTagName(tag));
        const expected = [[[a, c], [d, b]], [[a, e, c], [d, b]],
                          [[c, a, e], [d, b]], [[c, e], [b]]];
        function check(list, wanted) {
            if (list.length !== wanted.length || list[wanted.length] !== undefined)
                throw new Error('incorrect live tag length');
            for (let j = 0; j < wanted.length; ++j) {
                if (list[j] !== wanted[j])
                    throw new Error('incorrect live tag indexed identity at ' + j);
            }
        }
        for (let j = 0; j < tags.length; ++j) check(prior[j], expected[0][j]);
        window.compareLiveTags = n => {
            let phase = 0, calls = 0, matches = 0, liveChecks = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                if (k === Math.floor(n / 4)) {
                    b.appendChild(e);
                    phase = 1;
                } else if (k === Math.floor(n / 2)) {
                    root.insertBefore(c, a);
                    phase = 2;
                } else if (k === Math.floor(3 * n / 4)) {
                    a.remove();
                    phase = 3;
                }
                if (k === Math.floor(n / 4) || k === Math.floor(n / 2) ||
                    k === Math.floor(3 * n / 4)) {
                    for (let j = 0; j < tags.length; ++j) {
                        check(prior[j], expected[phase][j]);
                        ++liveChecks;
                    }
                }
                const i = k % tags.length;
                const list = root.getElementsByTagName(tags[i]);
                check(list, expected[phase][i]);
                matches += list.length;
                ++calls;
            }
            for (let j = 0; j < tags.length; ++j) {
                check(prior[j], expected[3][j]);
                ++liveChecks;
            }
            return JSON.stringify([performance.now() - start, calls, matches, liveChecks]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'live tags setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareLiveTags({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, matches, live_checks = json.loads(result)
    # The four phases contain 4, 5, 5 and 3 matching descendants per pair of calls.
    expected = (iterations // 8) * (4 + 5 + 5 + 3)
    if calls != iterations or matches != expected or live_checks != 8 or not page_ms >= 0:
        raise RuntimeError(f'invalid live tag batch: {result}')
    return page_ms, elapsed


def observer_disconnect(evaluate, count=8192):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const nodes = Array.from({length: count}, () => document.createElement('i'));
        const observer = new MutationObserver(() => {});
        const other = new MutationObserver(() => {});
        for (const node of nodes) observer.observe(node, {attributes: true});
        const last = nodes[count - 1];
        other.observe(last, {attributes: true});
        nodes[0].id = 'before';
        if (observer.takeRecords().length !== 1) throw Error('missing registration');
        nodes[0].id = 'queued';
        const start = performance.now();
        observer.disconnect();
        const elapsed = performance.now() - start;
        for (const node of nodes) node.id = 'after';
        if (observer.takeRecords().length || other.takeRecords().length !== 1)
            throw Error('disconnect changed the wrong registrations');
        observer.disconnect();
        observer.observe(last, {attributes: true});
        last.id = 'again';
        if (observer.takeRecords().length !== 1 || other.takeRecords().length !== 1)
            throw Error('observer did not reconnect');
        other.disconnect();
        observer.disconnect();
        return String(elapsed);
    })(''' + str(count) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def observer_filter(evaluate, iterations=2000):
    result = evaluate('''(() => {
        const root = document.createElement('div');
        let parent = root;
        for (let i = 1; i < 128; ++i)
            parent = parent.appendChild(document.createElement('div'));
        const text = parent.appendChild(document.createTextNode('start'));
        let delivered = 0, valid = true;
        const observer = new MutationObserver(records => {
            for (const record of records) {
                valid &&= record.type === 'characterData' && record.target === text &&
                    record.oldValue === (delivered === 0 ? 'start' : delivered % 2 ? 'a' : 'b');
                ++delivered;
            }
        });
        observer.observe(root, {attributes: true, subtree: true});
        parent.setAttribute('data-probe', 'yes');
        const probe = observer.takeRecords();
        if (probe.length !== 1 || probe[0].target !== parent || probe[0].type !== 'attributes')
            throw Error('inactive attributes subtree');
        window.compareFilter = n => {
            const start = performance.now();
            for (let i = 0; i < n; ++i) text.data = i % 2 ? 'b' : 'a';
            return String(performance.now() - start);
        };
        window.checkFilter = subtree => {
            const result = [delivered, valid, text.data, observer.takeRecords().length];
            observer.disconnect();
            if (subtree === undefined) {
                delete window.compareFilter;
                delete window.checkFilter;
            } else {
                text.data = 'start';
                delivered = 0;
                valid = true;
                observer.observe(root, {characterDataOldValue: true, subtree});
            }
            return JSON.stringify(result);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'observer filter setup failed: {result}')
    start = time.perf_counter()
    page_ms = float(evaluate(f'window.compareFilter({iterations})'))
    elapsed = (time.perf_counter() - start) * 1000
    # Cross an evaluation boundary for actual callback delivery before each check.
    filtered = json.loads(evaluate('window.checkFilter(true)'))
    evaluate('window.compareFilter(31)')
    matching = json.loads(evaluate('window.checkFilter(false)'))
    evaluate('window.compareFilter(31)')
    local = json.loads(evaluate('window.checkFilter()'))
    if (filtered != [0, True, 'a' if iterations % 2 else 'b', 0] or
            matching != [31, True, 'a', 0] or local != [0, True, 'a', 0] or not page_ms >= 0):
        raise RuntimeError(f'invalid observer filter: {filtered}, {matching}, {local}')
    return page_ms, elapsed


def observer(evaluate, iterations=10000):
    # Build both detached trees, strings and observer outside both timers.
    result = evaluate('''(() => {
        const observed = document.createElement('div');
        const watched = document.createTextNode('observed before');
        observed.appendChild(watched);
        const unrelated = document.createElement('div');
        let leaf = unrelated;
        for (let i = 0; i < 100; ++i) {
            const child = document.createElement('div');
            leaf.appendChild(child);
            leaf = child;
        }
        const text = document.createTextNode('unrelated before');
        leaf.appendChild(text);
        if (observed.parentNode !== null || unrelated.parentNode !== null ||
            observed.isConnected || unrelated.isConnected || text.isConnected)
            throw new Error('observer trees are not detached');
        const values = ['unrelated even', 'unrelated odd'];
        let delivered = 0;
        const observer = new MutationObserver(records => { delivered += records.length; });
        observer.observe(observed, {subtree: true, characterData: true, characterDataOldValue: true});
        window.compareObserver = n => {
            let calls = 0, checksum = 0;
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                const value = values[i % 2];
                text.data = value;
                if (text.data !== value)
                    throw new Error('incorrect unrelated text data at ' + i);
                checksum += text.data.length;
                ++calls;
            }
            const elapsed = performance.now() - start;
            const unrelatedRecords = observer.takeRecords().length;
            if (unrelatedRecords !== 0 || delivered !== 0 ||
                text.data !== values[(n - 1) % 2] || watched.data !== 'observed before' ||
                text.isConnected || watched.isConnected || unrelated.parentNode !== null ||
                observed.parentNode !== null)
                throw new Error('unrelated mutations affected observed tree or records');
            watched.data = 'observed after';
            const records = observer.takeRecords();
            if (records.length !== 1 || records[0].type !== 'characterData' ||
                records[0].target !== watched || records[0].oldValue !== 'observed before' ||
                watched.data !== 'observed after' || observer.takeRecords().length !== 0 ||
                delivered !== 0)
                throw new Error('incorrect positive observer record or oldValue');
            return JSON.stringify([elapsed, calls, checksum, unrelatedRecords, records.length]);
        };
        window.compareObserverCleanup = () => {
            observer.disconnect();
            delete window.compareObserver;
            delete window.compareObserverCleanup;
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'observer setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareObserver({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, checksum, unrelated, positive = json.loads(result)
    expected = (iterations + 1) // 2 * len('unrelated even') + iterations // 2 * len('unrelated odd')
    if (calls != iterations or checksum != expected or unrelated != 0 or positive != 1
            or not page_ms >= 0):
        raise RuntimeError(f'invalid observer batch: {result}')
    return page_ms, elapsed


def text_tail(evaluate):
    start = time.perf_counter()
    result = evaluate('''(() => {
        const value = '😀'.repeat(32768) + 'AB';
        const node = document.createTextNode(value);
        const range = document.createRange();
        range.setStart(node, value.length - 1);
        range.setEnd(node, value.length);
        let matches = 0;
        const start = performance.now();
        for (let i = 0; i < 200; ++i) {
            node.insertData(value.length - 1, 'xy');
            matches += range.endOffset === value.length + 2 && node.length === value.length + 2;
            node.deleteData(value.length - 1, 2);
            matches += range.endOffset === value.length && node.length === value.length;
        }
        const elapsed = performance.now() - start;
        if (node.data !== value || range.toString() !== 'B') throw Error('wrong final text');
        return JSON.stringify([elapsed, matches]);
    })()''')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != 400 or not page_ms >= 0:
        raise RuntimeError(f'invalid text edits: {result}')
    return page_ms, elapsed


def text_lengths(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const values = ['a'.repeat(2048), 'é'.repeat(2048), '界😀'.repeat(683)];
            const node = document.createTextNode('');
            window.readLengths = batches => {
                let sum = 0;
                const start = performance.now();
                for (let i = 0; i < batches; ++i) {
                    const text = values[i % values.length];
                    node.data = text;
                    for (let j = 0; j < 100; ++j) {
                        if (j === 50) node.appendData('😀');
                        const n = node.length;
                        if (n !== text.length + (j < 50 ? 0 : 2)) throw Error('stale length');
                        sum += n;
                    }
                    if (node.data !== text + '😀') throw Error('wrong text');
                }
                return JSON.stringify([performance.now() - start, sum]);
            };
        })()''')
    batches = 3 if warmup else 600
    start = time.perf_counter()
    result = evaluate(f'window.readLengths({batches})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, units = json.loads(result)
    if units != batches // 3 * (2049 + 2049 + 2050) * 100 or not page_ms >= 0:
        raise RuntimeError(f'invalid text lengths: {result}')
    return page_ms, elapsed


def text_siblings(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const rows = [], values = [];
            for (let i = 0; i < 32; ++i) {
                const row = document.createElement('div');
                const value = String.fromCharCode(65 + i) + '0123456789'.repeat(12) + 'abcdefg';
                for (const ch of value) row.appendChild(document.createTextNode(ch));
                if (row.childNodes.length !== 128) throw Error('expected split text');
                rows.push(row);
                values.push(value);
            }
            window.readTextSiblings = count => {
                let matches = 0;
                const start = performance.now();
                for (let i = 0; i < count; ++i)
                    matches += rows[i & 31].textContent === values[i & 31];
                const elapsed = performance.now() - start;
                const row = rows[0], first = row.firstChild;
                first.data = '界😀';
                if (row.textContent !== '界😀' + values[0].slice(1)) throw Error('stale text');
                first.data = values[0][0];
                const outer = document.createElement('div');
                outer.innerHTML = 'before<section>a<b>b<i>c</i>d</b><!--skip-->e</section>after';
                const root = outer.firstElementChild;
                if (root.textContent !== 'abcde') throw Error('wrong subtree bounds');
                root.firstElementChild.remove();
                if (root.textContent !== 'ae' || outer.textContent !== 'beforeaeafter')
                    throw Error('wrong text after removal');
                const title = document.createElement('title');
                title.append('left', root, 'right');
                if (title.text !== 'leftright' || title.textContent !== 'leftaeright')
                    throw Error('child and descendant text must differ');
                return JSON.stringify([elapsed, matches]);
            };
        })()''')
    count = 1024 if warmup else 32768
    start = time.perf_counter()
    result = evaluate(f'window.readTextSiblings({count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != count or not page_ms > 0:
        raise RuntimeError(f'invalid text siblings: {result}')
    return page_ms, elapsed


def wide_getters(evaluate, warmup=False):
    if warmup:
        evaluate(r'''(() => {
            const strings = ['\ud800', '\udfff'].map(c => c + 'a\0界😀'.repeat(13107));
            const nodes = strings.map(s => document.createTextNode(s));
            window.readWide = count => {
                const first = nodes[0].data;
                const start = performance.now();
                for (let i = 0; i < count; ++i) {
                    const k = i & 1;
                    if (nodes[k].data !== strings[k]) throw Error('wrong text at ' + i);
                }
                const elapsed = performance.now() - start;
                if (first.length !== 65536 || first !== strings[0]) throw Error('lost retained text');
                return String(elapsed);
            };
            return 'ready';
        })()''')
    start = time.perf_counter()
    result = evaluate(f'window.readWide({64 if warmup else 1024})')
    return float(result), (time.perf_counter() - start) * 1000


def wide_setters(evaluate, warmup=False):
    if warmup:
        evaluate(r'''(() => {
            const node = document.createTextNode('');
            const prefix = 'a'.repeat(16383);
            const values = [prefix + '界', prefix + '\ud800'];
            window.writeWide = count => {
                const start = performance.now();
                for (let i = 0; i < count; ++i) {
                    node.data = values[i & 1];
                    if (i % 257 === 0 && node.data !== values[i & 1]) throw Error('wrong text at ' + i);
                }
                const elapsed = performance.now() - start;
                if (node.length !== 16384 || node.data.charCodeAt(16383) !== 0xd800)
                    throw Error('lost trailing surrogate');
                return String(elapsed);
            };
        })()''')
    start = time.perf_counter()
    result = evaluate(f'window.writeWide({256 if warmup else 4096})')
    return float(result), (time.perf_counter() - start) * 1000


def text_arguments(evaluate, warmup=False, *, mode='data'):
    if warmup:
        evaluate(r'''(mode => {
            const parent = document.createElement('div');
            const node = parent.appendChild(document.createTextNode('before'));
            if (mode === 'textContent') {
                for (const value of ['\ud800\0界', 'null', null, 'undefined', undefined]) {
                    node.textContent = value;
                    if (node.data !== (value ?? '')) throw Error('nullable text conversion');
                }
                node.textContent = {toString() { node.nodeValue = 'inner'; return 'outer'; }};
                if (node.data !== 'outer') throw Error('nested setter lost text');
            } else if (mode === 'replaceData') {
                const index = {valueOf() { node.replaceData(0, 6, 'inner'); return 1; }};
                node.replaceData(index, 3, '\ud800\0界');
                if (node.data !== 'i\ud800\0界r') throw Error('nested replacement lost text');
                for (const count of [3, 4, 0xffffffff]) {
                    const probe = document.createTextNode('A😀Z');
                    const range = document.createRange();
                    range.setStart(probe, 2);
                    range.setEnd(probe, 4);
                    const observer = new MutationObserver(() => {});
                    observer.observe(probe, {characterDataOldValue: true});
                    probe.replaceData(0, count, '\ud800\0界');
                    const records = observer.takeRecords();
                    observer.disconnect();
                    if (records.length !== 1 || records[0].oldValue !== 'A😀Z' ||
                        probe.data !== '\ud800\0界' + (count === 3 ? 'Z' : '') ||
                        range.startOffset !== 0 || range.endOffset !== (count === 3 ? 4 : 0))
                        throw Error('incorrect replacement at count ' + count);
                }
            }
            const fills = ['a', 'é', '界'].map(ch => ch.repeat(1019));
            const values = Array.from({length: 16384 + 1024}, (_, i) =>
                fills[i % 3] + String(i).padStart(5, '0'));
            if (new Set(values).size !== values.length || values.some(v => v.length !== 1024))
                throw Error('invalid text arguments');
            window.writeTextArguments = (first, end) => {
                let checksum = 0;
                const start = performance.now();
                for (let i = first; i < end; ++i) {
                    if (mode === 'replaceData') node.replaceData(0, 1024, values[i]);
                    else if (mode === 'textContent') node.textContent = values[i];
                    else node.data = values[i];
                    checksum += node.length;
                }
                const elapsed = performance.now() - start;
                if (parent.firstChild !== node || node.length !== 1024 || node.data !== values[end - 1])
                    throw Error('incorrect final text node');
                return JSON.stringify([elapsed, checksum]);
            };
        })(''' + json.dumps(mode) + ')')
    first, end = (16384, 17408) if warmup else (0, 16384)
    start = time.perf_counter()
    result = evaluate(f'window.writeTextArguments({first}, {end})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, checksum = json.loads(result)
    if checksum != (end - first) * 1024 or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid text arguments: {result}')
    return page_ms, elapsed


def enum_arguments(evaluate, warmup=False, *, repeated=False):
    if warmup:
        evaluate('''(() => {
            const xhr = new XMLHttpRequest();
            // Keep the same flat input pool alive across both RSS snapshots in both modes.
            const values = Array.from({length: 101000}, (_, i) =>
                String(i).padStart(256, 'x').split('').join(''));
            window.writeEnumArguments = (first, count, stride) => {
                xhr.responseType = 'json';
                if (xhr.responseType !== 'json') throw Error('valid enum ignored');
                const start = performance.now();
                for (let i = 0; i < count; ++i) {
                    xhr.responseType = values[first + i * stride];
                    if (xhr.responseType !== 'json') throw Error('invalid enum accepted at ' + i);
                }
                const elapsed = performance.now() - start;
                xhr.responseType = 'text';
                return JSON.stringify([elapsed, xhr.responseType]);
            };
        })()''')
    args = '100000, 1000, 1' if warmup else f'0, 100000, {0 if repeated else 1}'
    start = time.perf_counter()
    result = evaluate(f'window.writeEnumArguments({args})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, selected = json.loads(result)
    if selected != 'text' or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid enum arguments: {result}')
    return page_ms, elapsed


def text_writes(evaluate, count=15000):
    # Preallocate distinct detached nodes and Latin1 strings outside both timers.
    result = evaluate(r'''(n => {
        const nodes = [];
        const values = ['text even', 'caf\u00e9 odd'];
        for (let i = 0; i < n; ++i) {
            const node = document.createTextNode('before');
            if (node.parentNode !== null || node.isConnected || node.data !== 'before')
                throw new Error('incorrect detached text setup at ' + i);
            nodes.push(node);
        }
        if (new Set(nodes).size !== n)
            throw new Error('text nodes are not distinct');
        window.compareTextWrites = () => {
            const start = performance.now();
            for (let i = 0; i < nodes.length; ++i)
                nodes[i].data = values[i % 2];
            const elapsed = performance.now() - start;
            let checksum = 0;
            for (let i = 0; i < nodes.length; ++i) {
                const value = nodes[i].data;
                if (value !== values[i % 2] || nodes[i].parentNode !== null || nodes[i].isConnected)
                    throw new Error('incorrect detached text data at ' + i);
                checksum += value.length;
            }
            // Create the only Range after timing, on a separate detached node.
            const text = document.createTextNode('range before');
            const range = document.createRange();
            range.setStart(text, 2);
            range.setEnd(text, 5);
            if (range.startContainer !== text || range.endContainer !== text ||
                range.startOffset !== 2 || range.endOffset !== 5 || range.collapsed)
                throw new Error('incorrect positive live Range setup');
            text.data = 'range after';
            if (text.data !== 'range after' || range.startContainer !== text ||
                range.endContainer !== text || range.startOffset !== 0 ||
                range.endOffset !== 0 || !range.collapsed)
                throw new Error('text replacement did not reset live Range offsets');
            return JSON.stringify([elapsed, nodes.length, checksum, 1]);
        };
        return 'ready';
    })(''' + str(count) + ')')
    if result != 'ready':
        raise RuntimeError(f'text writes setup failed: {result}')
    start = time.perf_counter()
    result = evaluate('window.compareTextWrites()')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, written, checksum, positive = json.loads(result)
    expected = (count + 1) // 2 * len('text even') + count // 2 * len('caf\u00e9 odd')
    if written != count or checksum != expected or positive != 1 or not page_ms >= 0:
        raise RuntimeError(f'invalid text writes batch: {result}')
    return page_ms, elapsed


def empty_style(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const style = document.head.appendChild(document.createElement('style'));
            const observer = new MutationObserver(() => {});
            observer.observe(style, {childList: true});
            window.clearEmptyStyle = n => {
                let cleared = 0;
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    if (i & 1) style.textContent = '';
                    else style.innerHTML = '';
                    cleared += !style.hasChildNodes();
                }
                const elapsed = performance.now() - start;
                if (observer.takeRecords().length || style.sheet.cssRules.length)
                    throw Error('unexpected child mutation or rule');
                style.textContent = 'body { color: red }';
                if (style.sheet.cssRules.length !== 1) throw Error('missing rule');
                style.innerHTML = '';
                if (style.sheet.cssRules.length || observer.takeRecords().length !== 2)
                    throw Error('missed real changes');
                return JSON.stringify([elapsed, cleared]);
            };
        })()''')
    count = 100 if warmup else 50000
    start = time.perf_counter()
    result = evaluate(f'window.clearEmptyStyle({count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, cleared = json.loads(result)
    if cleared != count or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid empty style writes: {result}')
    return page_ms, elapsed


def css_adoption(evaluate, warmup=False):
    if warmup:
        result = evaluate('''(() => {
            const main = document.querySelector('main');
            const sheet = i => {
                const s = new CSSStyleSheet();
                s.replaceSync(`main { color: rgb(${i}, 1, 2) }`);
                return s;
            };
            const retained = Array.from({length: 64}, (_, i) => sheet(i));
            const extra = sheet(64);
            document.adoptedStyleSheets = retained;
            const list = document.adoptedStyleSheets;
            window.compareCssAdoption = n => {
                let completed = 0;
                const start = performance.now();
                for (let i = 0; i < n; ++i) {
                    const length = list.push(extra);
                    if (list.pop() === extra && length === 65) ++completed;
                }
                const elapsed = performance.now() - start;
                if (list !== document.adoptedStyleSheets || list.length !== 64 ||
                    !retained.every((s, i) => list[i] === s) || document.styleSheets.length !== 0)
                    throw new Error('incorrect retained adopted stylesheets');
                const color = () => getComputedStyle(main).color;
                const restored = color();
                list.push(extra);
                const override = color();
                list.pop();
                return JSON.stringify([elapsed, completed, restored, override, color()]);
            };
            return 'ready';
        })()''')
        if result != 'ready':
            raise RuntimeError(f'CSS adoption setup failed: {result}')
    pairs = 10 if warmup else 200
    start = time.perf_counter()
    result = evaluate(f'window.compareCssAdoption({pairs})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, completed, *colors = json.loads(result)
    if (completed != pairs or not page_ms >= 0 or
            colors != ['rgb(63, 1, 2)', 'rgb(64, 1, 2)', 'rgb(63, 1, 2)']):
        raise RuntimeError(f'invalid CSS adoption batch: {result}')
    return page_ms, elapsed


def css_style_churn(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const target = document.querySelector('main');
            const margin = () => getComputedStyle(target).marginLeft;
            const prefix = Array.from({length: 64}, (_, i) =>
                `.item${i} { padding: ${i}px; color: navy; display: block; }`).join(' ');
            window.compareStyleChurn = (offset, count) => {
                if (margin() !== '0px') throw Error('unexpected initial margin');
                const start = performance.now();
                let i = 0;
                for (; i < count; ++i) {
                    const style = document.createElement('style');
                    const value = `${10000 + offset + i}px`;
                    style.textContent = prefix + `main { margin-left: ${value}; }`;
                    document.head.appendChild(style);
                    if (margin() !== value) throw Error('style did not apply at ' + i);
                    style.remove();
                    if (margin() !== '0px') throw Error('style still applied at ' + i);
                }
                return JSON.stringify([performance.now() - start, i]);
            };
        })()''')
    offset, count = (0, 20) if warmup else (20, 1600)
    start = time.perf_counter()
    result = evaluate(f'window.compareStyleChurn({offset}, {count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, checked = json.loads(result)
    if checked != count or not page_ms >= 0:
        raise RuntimeError(f'invalid stylesheet churn: {result}')
    return page_ms, elapsed


def style_fragments(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const style = document.createElement('style');
            style.append('main { padding-left: ');
            for (let i = 0; i < 256; i++) style.append(' ');
            const last = document.createTextNode('1px }');
            style.append(last);
            document.head.append(style);
            const live = getComputedStyle(document.querySelector('main'));
            window.editFragments = count => {
                const start = performance.now();
                for (let i = 0; i < count; i++) {
                    const value = `${2 + i % 7}px`;
                    last.data = value + ' }';
                    if (live.paddingLeft !== value) throw Error('stale style at ' + i);
                }
                return String(performance.now() - start);
            };
        })()''')
    start = time.perf_counter()
    page_ms = float(evaluate(f'window.editFragments({16 if warmup else 512})'))
    elapsed = (time.perf_counter() - start) * 1000
    if not page_ms >= 0:
        raise RuntimeError('invalid style fragment timing')
    return page_ms, elapsed


def keyframe_writes(evaluate, warmup=False):
    script = '''(count => {
        const sheet = document.createElement('style'), box = document.createElement('div');
        sheet.textContent = '@keyframes fade { from { opacity: 0 } to { opacity: 1 } }';
        document.head.append(sheet);
        box.style.animation = 'fade 2s linear -1s paused';
        document.body.append(box);
        const rule = sheet.sheet.cssRules[0].cssRules[1], live = getComputedStyle(box);
        if (live.opacity !== '0.5') throw Error('initial animation');
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            rule.keyText = i % 2 ? '100%' : 'to';
            if (live.opacity !== '0.5') throw Error('changed animation');
        }
        const elapsed = performance.now() - start;
        rule.keyText = '50%';
        if (live.opacity !== '1') throw Error('missed keyframe edit');
        rule.keyText = 'to';
        if (live.opacity !== '0.5') throw Error('missed keyframe restoration');
        box.remove(); sheet.remove();
        return String(elapsed);
    })'''
    start = time.perf_counter()
    page_ms = float(evaluate(f'{script}({16 if warmup else 256})'))
    elapsed = (time.perf_counter() - start) * 1000
    if not page_ms >= 0:
        raise RuntimeError('invalid keyframe timing')
    return page_ms, elapsed


def inline_css_text(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const prefix = Array.from({length: 127}, (_, i) => `--p${i}: ${i}; `).join('');
            const expected = [prefix + '--v: 0;', prefix + '--v: 1;'];
            window.readInlineCss = count => {
                const el = document.createElement('div'), style = el.style;
                style.cssText = expected[0];
                if (style.length !== 128 || style.cssText !== expected[0]) throw Error('initial style');
                let bit = 0;
                const start = performance.now();
                for (let i = 0; i < count; ++i) {
                    if (i % 64 === 0) {
                        bit ^= 1;
                        style.setProperty('--v', String(bit));
                    }
                    if (style.cssText !== expected[bit]) throw Error('stale cssText at ' + i);
                }
                const ms = performance.now() - start;
                el.setAttribute('style', 'WIDTH:1px; bad:value');
                const clone = el.cloneNode(false);
                if (style.cssText !== 'width: 1px;' || clone.style.cssText !== 'width: 1px;')
                    throw Error('raw style normalization');
                style.removeProperty('width');
                if (style.cssText !== '' || clone.style.cssText !== 'width: 1px;') throw Error('property removal');
                clone.removeAttribute('style');
                if (clone.style.cssText !== '') throw Error('attribute removal');
                return String(ms);
            };
        })()''')
    count = 128 if warmup else 4096
    start = time.perf_counter()
    page_ms = float(evaluate(f'window.readInlineCss({count})'))
    elapsed = (time.perf_counter() - start) * 1000
    if not (page_ms > 0 or warmup and page_ms == 0):
        raise RuntimeError('invalid inline cssText timing')
    return page_ms, elapsed


def slotted_style(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const host = document.querySelector('main');
            const shadow = host.attachShadow({mode: 'open'});
            shadow.innerHTML = '<slot name="x"></slot>';
            const child = host.appendChild(document.createElement('div'));
            child.slot = 'x';
            let leaf = child;
            for (let i = 0; i < 128; ++i) leaf = leaf.appendChild(document.createElement('span'));
            const style = getComputedStyle(leaf);
            const first = style.item(0);
            if (!first || child.assignedSlot !== shadow.firstChild) throw Error('missing slotted style');
            void leaf.offsetWidth;
            window.readSlottedStyle = count => {
                const start = performance.now();
                for (let i = 0; i < count; ++i)
                    if (style.item(0) !== first) throw Error('lost property at ' + i);
                return String(performance.now() - start);
            };
        })()''')
    count = 64 if warmup else 4096
    start = time.perf_counter()
    page_ms = float(evaluate(f'window.readSlottedStyle({count})'))
    return page_ms, (time.perf_counter() - start) * 1000


def computed_names(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const el = document.querySelector('main');
            const standard = Array.from(getComputedStyle(el));
            if (!standard.includes('color') || !standard.includes('display')) throw Error('missing style');
            const custom = Array.from({length: 512}, (_, i) => '--c' + i);
            el.style.cssText = custom.map(name => name + ':1').join(';');
            const expected = new Set([...standard, ...custom]);
            let rows;
            window.readNames = count => {
                rows = new Array(count);
                const start = performance.now();
                for (let i = 0; i < count; ++i) rows[i] = Array.from(getComputedStyle(el));
                return String(performance.now() - start);
            };
            window.checkNames = () => {
                for (const row of rows) {
                    if (row.length !== expected.size || new Set(row).size !== expected.size ||
                        !row.every(name => expected.has(name))) throw Error('incorrect computed names');
                }
                return String(rows.length);
            };
        })()''')
    count = 2 if warmup else 50
    start = time.perf_counter()
    page_ms = float(evaluate(f'window.readNames({count})'))
    elapsed = (time.perf_counter() - start) * 1000
    if evaluate('window.checkNames()') != str(count) or not (page_ms > 0 or warmup and page_ms == 0):
        raise RuntimeError('invalid computed style enumeration')
    return page_ms, elapsed


def rule_presence(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync('.row {color:red}'.repeat(32768));
            const rules = sheet.cssRules;
            if (rules.length !== 32768) throw Error('incomplete sheet');
            window.probeRules = n => {
                let hits = 0;
                const start = performance.now();
                for (let i = 0; i < n; ++i) hits += i in rules;
                const elapsed = performance.now() - start;
                if (32768 in rules || rules[0].selectorText !== '.row') throw Error('wrong bounds');
                return JSON.stringify([elapsed, hits]);
            };
        })()''')
    count = 64 if warmup else 32768
    start = time.perf_counter()
    result = evaluate(f'window.probeRules({count})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, hits = json.loads(result)
    if hits != count or (not warmup and not page_ms > 0):
        raise RuntimeError(f'invalid rule presence checks: {result}')
    return page_ms, elapsed


def css_rule_scan(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const sheet = new CSSStyleSheet();
            const selectors = Array.from({length: 256}, (_, i) =>
                `.panel${i} > a.item[data-key="value${i}"]:not(.disabled), .panel${i} > button.item:not(.hidden)`);
            sheet.replaceSync(selectors.map(s => s + ' { color: red; }').join(' '));
            const rules = sheet.cssRules;
            window.compareCssRules = rounds => {
                let count = 0;
                const start = performance.now();
                for (let pass = 0; pass < rounds; ++pass) {
                    let i = 0;
                    for (const rule of rules) {
                        if (rule.selectorText !== selectors[i++] || rule.style.color !== 'red')
                            throw Error('wrong CSS rule at ' + i);
                        ++count;
                    }
                }
                const elapsed = performance.now() - start;
                const last = rules[255];
                last.selectorText = '.changed';
                last.selectorText = '[';
                if (last.selectorText !== '.changed') throw Error('stale selector');
                last.selectorText = selectors[255];
                if (last.selectorText !== selectors[255]) throw Error('unrestored selector');
                return JSON.stringify([elapsed, count]);
            };
        })()''')
    rounds = 2 if warmup else 50
    start = time.perf_counter()
    result = evaluate(f'window.compareCssRules({rounds})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count = json.loads(result)
    if count != rounds * 256 or not page_ms >= 0:
        raise RuntimeError(f'invalid CSS rule scan: {result}')
    return page_ms, elapsed


def font_rules(evaluate, warmup=False):
    script = '''(n => {
        if (n === 8) {
            const bulk = document.createElement('style');
            bulk.textContent = Array.from({length:8192}, (_, i) => `.r${i}{color:red}`).join('');
            const edits = document.createElement('style');
            document.head.append(bulk, edits);
            if (bulk.sheet.cssRules.length !== 8192) throw Error('missing background rules');
            window.fontEditSheet = edits.sheet;
        }
        const fonts = document.fonts, sheet = window.fontEditSheet;
        if (fonts.size || sheet.cssRules.length) throw Error('unexpected initial state');
        const rule = '@font-face{font-family:Probe;src:local("ProbeMissing")}';
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            sheet.insertRule(rule, 0);
            if (fonts.size !== 1) throw Error('missing font after insertion');
            sheet.deleteRule(0);
            if (fonts.size !== 0) throw Error('stale font after deletion');
        }
        return JSON.stringify([performance.now() - start, n]);
    })'''
    cycles = 8 if warmup else 256
    start = time.perf_counter()
    result = evaluate(f'{script}({cycles})')
    elapsed = (time.perf_counter() - start) * 1000
    page, count = json.loads(result)
    if count != cycles or not page >= 0:
        raise RuntimeError(f'invalid font rule edits: {result}')
    return page, elapsed


def font_demand(evaluate, warmup=False):
    count = 2 if warmup else 64
    script = '''(n => {
        window.fontResult = 'pending';
        const span = document.createElement('span');
        span.textContent = 'iiii';
        span.style.font = `40px Family${n}x${n-1}, monospace`;
        document.body.append(span);
        const fallback = span.offsetWidth;
        const sheet = document.createElement('style');
        sheet.textContent = Array.from({length:n}, (_, i) =>
            `@font-face {font-family:Family${n}x${i};src:url(/fonts/Ahem.ttf?${n}-${i})}`).join('');
        const start = performance.now();
        document.head.append(sheet);
        span.offsetWidth;
        document.fonts.ready.then(() => {
            const width = span.offsetWidth;
            const elapsed = performance.now() - start;
            window.fontResult = JSON.stringify([elapsed, fallback, width, sheet.sheet.cssRules.length]);
            if (n === 2) { span.remove(); sheet.remove(); }
        });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({count})') != 'started':
        raise RuntimeError('font load did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.fontResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            page, fallback, width, rules = json.loads(result)
            if rules != count or fallback == 160 or width != 160 or not page >= 0:
                raise RuntimeError(f'invalid font layout: {result}')
            return page, elapsed
        time.sleep(0.005)
    raise TimeoutError('font readiness did not settle')


def font_check(evaluate, warmup=False, repeated=False, subsets=None):
    script = '''((n, repeated, subsets) => {
        const set = document.fonts, faces = [], hits = [], misses = [];
        for (let i = 0; i < 512; ++i) {
            const family = 'PerfFace' + (subsets ? 511 : i);
            const face = new FontFace(family, 'url(data:font/woff2;base64,AA==)');
            if (subsets && i !== 511)
                face.unicodeRange = subsets === 'overlap' ? 'U+400-5FF' : 'U+' + (0x400 + i).toString(16);
            set.add(face);
            faces.push(face);
            hits.push('100px PerfFace' + i);
            misses.push('100px PerfMiss' + i);
        }
        function verify() {
            if (set.size !== faces.length || faces.some(f => !set.has(f) || f.status !== 'unloaded'))
                throw Error('unexpected font identity or status');
        }
        verify();
        // An unloaded match returns false; a missing family needs no load.
        if (repeated) faces[511].unicodeRange = subsets === 'overlap' ? 'U+41, U+400-5FF' : 'U+0041';
        const hitText = subsets === 'overlap' ? String.fromCodePoint(0x400) : 'A';
        let hitTrue = 0, missTrue = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            hitTrue += set.check(repeated ? hits[511] : hits[i & 511], hitText);
            missTrue += repeated ? set.check(hits[511], 'B') : set.check(misses[i & 511], 'A');
        }
        const elapsed = performance.now() - start;
        verify();
        const face = faces[511], original = hits[511], renamed = misses[511];
        if (subsets) {
            // Select the best weight before testing its Unicode coverage.
            face.weight = '700';
            if (!set.check(original, 'A') || set.check('700 ' + original, 'A'))
                throw Error('stale font weight');
            face.weight = '400';
        }
        if (set.check(original, 'A') || !set.delete(face) || set.has(face) || !set.check(original, 'A'))
            throw Error('incorrect font deletion');
        set.add(face);
        if (set.check(original, 'A')) throw Error('font not restored');
        face.family = 'PerfMiss511';
        if (!set.check(original, 'A') || set.check(renamed, 'A')) throw Error('stale font family');
        // Chromium keeps a stale family when renaming back into a populated family.
        if (subsets && !set.delete(face)) throw Error('renamed face missing');
        face.family = 'PerfFace511';
        if (subsets) set.add(face);
        if (set.check(original, 'A') || !set.check(renamed, 'A')) throw Error('font family not restored');
        face.unicodeRange = 'U+0042';
        if (!set.check(original, 'A') || set.check(original, 'B')) throw Error('stale Unicode range');
        face.unicodeRange = subsets ? 'U+0041' : 'U+0000-10FFFF';
        if (set.check(original, 'A')) throw Error('Unicode range not restored');
        verify();
        set.clear();
        if (set.size !== 0 || !set.check(original, 'A')) throw Error('fonts not cleared');
        return JSON.stringify([elapsed, hitTrue, missTrue]);
    })'''
    pairs = 512 if warmup else (4096 if subsets else 8192)
    start = time.perf_counter()
    result = evaluate(f'{script}({pairs}, {json.dumps(repeated or bool(subsets))}, {json.dumps(subsets)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, hit_true, miss_true = json.loads(result)
    if hit_true != 0 or miss_true != pairs or not page_ms >= 0:
        raise RuntimeError(f'invalid font checks: {result}')
    return page_ms, elapsed


def collections(evaluate, iterations=20000):
    script = '''(n => {
        const root = document.querySelector('main');
        const a = document.createElement('i'), b = document.createElement('b');
        root.replaceChildren(a, b);
        const lists = new Set();
        let count = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const list = root.querySelectorAll(i % 2 ? 'i' : 'b');
            if (list.length !== 1 || list[0] !== (i % 2 ? a : b))
                throw new Error('incorrect collection at ' + i);
            count += list.length;
            lists.add(list);
        }
        return JSON.stringify([performance.now() - start, count, lists.size]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, unique = json.loads(result)
    if (count != iterations or unique != iterations or not page_ms >= 0
            or (iterations == 20000 and page_ms == 0)):
        raise RuntimeError(f'invalid collection batch: {result}')
    return page_ms, elapsed


def events(evaluate, iterations=20000):
    script = '''(n => {
        const seen = new Set();
        let calls = 0, checksum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const type = 'event-' + i;
            const bubbles = !!(i & 1), cancelable = !!(i & 2), composed = !!(i & 4);
            const event = new Event(type, {bubbles, cancelable, composed});
            const trusted = Object.getOwnPropertyDescriptor(event, 'isTrusted');
            if (seen.has(event) || !(event instanceof Event) ||
                Object.getPrototypeOf(event) !== Event.prototype ||
                event.type !== type || event.bubbles !== bubbles ||
                event.cancelable !== cancelable || event.composed !== composed ||
                event.target !== null || event.currentTarget !== null || event.eventPhase !== 0 ||
                event.defaultPrevented !== false || event.isTrusted !== false ||
                !Number.isFinite(event.timeStamp) || event.timeStamp < 0 ||
                !trusted || typeof trusted.get !== 'function' || trusted.set !== undefined ||
                trusted.enumerable !== true || trusted.configurable !== false ||
                'value' in trusted || 'writable' in trusted ||
                trusted.get !== Object.getOwnPropertyDescriptor(event, 'isTrusted').get ||
                trusted.get.call(event) !== false)
                throw new Error('incorrect Event or isTrusted descriptor at ' + i);
            event.preventDefault();
            if (event.defaultPrevented !== cancelable || event.isTrusted !== false)
                throw new Error('incorrect Event cancellation at ' + i);
            seen.add(event);
            checksum += event.type.length + Number(event.bubbles) +
                        Number(event.defaultPrevented) + Number(event.composed);
            ++calls;
        }
        const elapsed = performance.now() - start;
        window.compareEvents = seen;
        return JSON.stringify([elapsed, calls, seen.size, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, unique, checksum = json.loads(result)
    expected = sum(len(f'event-{i}') + bool(i & 1) + bool(i & 2) + bool(i & 4)
                   for i in range(iterations))
    if calls != iterations or unique != iterations or checksum != expected or not page_ms >= 0:
        raise RuntimeError(f'invalid Event batch: {result}')
    return page_ms, elapsed


def listeners(evaluate, iterations=20000):
    # Construct and register once, outside both timers; retain them for loaded RSS.
    result = evaluate('''(() => {
        const target = new EventTarget();
        const event = new Event('compare-listener');
        let functionCalls = 0, objectCalls = 0, invalid = 0;
        function listener(received) {
            if (this !== target || received !== event || received.currentTarget !== target)
                ++invalid;
            ++functionCalls;
        }
        const object = {
            handleEvent(received) {
                if (this !== object || received !== event || received.currentTarget !== target)
                    ++invalid;
                ++objectCalls;
            }
        };
        target.addEventListener(event.type, listener);
        target.addEventListener(event.type, object);
        window.compareListeners = n => {
            functionCalls = 0;
            objectCalls = 0;
            invalid = 0;
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                const dispatched = target.dispatchEvent(event);
                // Listener exceptions are reported, not rethrown by dispatchEvent.
                if (dispatched !== true || invalid !== 0 ||
                    functionCalls !== i + 1 || objectCalls !== i + 1 ||
                    event.currentTarget !== null)
                    throw new Error('incorrect listener receiver, event, currentTarget or counts at ' + i);
            }
            return JSON.stringify([performance.now() - start, functionCalls, objectCalls, invalid]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'listener setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareListeners({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, function_calls, object_calls, invalid = json.loads(result)
    if (function_calls != iterations or object_calls != iterations or invalid != 0
            or not page_ms >= 0):
        raise RuntimeError(f'invalid listener batch: {result}')
    return page_ms, elapsed


def input_events(evaluate, iterations=10000):
    result = evaluate('''(() => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('input events requires an empty main');
        const form = document.createElement('form');
        root.appendChild(form);
        const inputs = [], values = [];
        const pattern = '[A-Z]{2}[0-9]{4}';
        function checkInputs() {
            for (let i = 0; i < inputs.length; ++i) {
                const input = inputs[i], mismatch = i % 2 === 1;
                if (!input.isConnected || input.form !== form || input.type !== 'text' ||
                    input.value !== values[i] || input.pattern !== pattern ||
                    input.validity.patternMismatch !== mismatch || input.validity.valid !== !mismatch ||
                    input.selectionStart !== 1 || input.selectionEnd !== 4 ||
                    input.selectionDirection !== 'backward')
                    throw new Error('incorrect text input state at ' + i);
            }
        }
        for (let i = 0; i < 100; ++i) {
            const input = document.createElement('input');
            input.type = 'text';
            input.pattern = pattern;
            values.push((i % 2 ? 'Ab' : 'AB') + (1000 + i));
            input.value = values[i];
            form.appendChild(input);
            input.setSelectionRange(1, 4, 'backward');
            inputs.push(input);
        }
        checkInputs();
        const event = new MouseEvent('mousemove', {bubbles: true, cancelable: true});
        let moves = 0, edits = 0, changes = 0;
        form.addEventListener('mousemove', e => {
            if (e === event && e.target === inputs[moves % inputs.length] &&
                e.currentTarget === form && e.isTrusted === false) ++moves;
            else moves = NaN;
        });
        form.addEventListener('input', () => ++edits, true);
        form.addEventListener('change', () => ++changes, true);
        window.compareInputEvents = n => {
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                if (!inputs[i % inputs.length].dispatchEvent(event) || moves !== i + 1)
                    throw new Error('incorrect mousemove delivery at ' + i);
            }
            const elapsed = performance.now() - start;
            checkInputs();
            return JSON.stringify([elapsed, inputs.length, moves, edits, changes]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'input events setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareInputEvents({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, inputs, moves, edits, changes = json.loads(result)
    if inputs != 100 or moves != iterations or edits != 0 or changes != 0 or not page_ms >= 0:
        raise RuntimeError(f'invalid input events batch: {result}')
    return page_ms, elapsed


def create_events(evaluate, iterations=5000, *, interface):
    script = '''((n, name) => {
        const events = [];
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const event = name === 'TouchEvent' ? new TouchEvent('') : document.createEvent(name);
            if (!(event instanceof Event) || event.type !== '' ||
                event.bubbles !== false || event.cancelable !== false ||
                event.composed !== false || event.defaultPrevented !== false ||
                event.isTrusted !== false || event.target !== null ||
                event.currentTarget !== null || event.eventPhase !== 0 ||
                !Number.isFinite(event.timeStamp) || event.timeStamp < 0)
                throw new Error('incorrect uninitialized ' + name + ' at ' + i);
            events.push(event);
        }
        const elapsed = performance.now() - start;
        const lists = new Set();
        for (const event of [events[0], events[n - 1]]) {
            if (name === 'DragEvent') {
                if (!(event instanceof DragEvent) || !(event instanceof MouseEvent) ||
                    event.dataTransfer !== null || event.clientX !== 0)
                    throw new Error('incorrect DragEvent inheritance or defaults');
                continue;
            }
            for (const key of ['touches', 'targetTouches', 'changedTouches']) {
                const list = event[key];
                if (!(list instanceof TouchList) || list.length !== 0 ||
                    list.item(0) !== null || list[0] !== undefined ||
                    event[key] !== list || lists.has(list))
                    throw new Error('incorrect empty TouchList or shared identity: ' + key);
                lists.add(list);
            }
        }
        window.compareEvents = events;
        return JSON.stringify([elapsed, events.length, new Set(events).size, lists.size]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations}, {json.dumps(interface)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, unique, lists = json.loads(result)
    expected_lists = 6 if interface == 'TouchEvent' else 0
    if count != iterations or unique != iterations or lists != expected_lists or not page_ms >= 0:
        raise RuntimeError(f'invalid {interface} batch: {result}')
    return page_ms, elapsed


def form_values(evaluate, iterations=1000, count=200):
    # Connect clean controls and prepare strings/selection outside both timers.
    result = evaluate('''(count => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('form values requires an empty main');
        const inputs = [], original = [], changed = [], clean = [];
        for (let i = 0; i < count; ++i) {
            const input = document.createElement('input');
            input.type = i % 20 < 10 ? 'text' : 'password';
            original.push('original-' + i);
            changed.push('changed-value-' + i);
            input.defaultValue = original[i];
            root.appendChild(input);
            input.setSelectionRange(1, 4, 'backward');
            if (!input.isConnected || input.value !== original[i] ||
                input.selectionStart !== 1 || input.selectionEnd !== 4 ||
                input.selectionDirection !== 'backward')
                throw new Error('incorrect form value setup at ' + i);
            inputs.push(input);
        }
        // Untouched controls prove that defaultValue updates a non-dirty value.
        for (const type of ['text', 'password']) {
            const input = document.createElement('input');
            input.type = type;
            input.defaultValue = 'clean';
            root.appendChild(input);
            clean.push(input);
        }
        window.compareFormValues = n => {
            let writes = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                for (let i = 0; i < inputs.length; ++i) {
                    inputs[i].value = i % 10 === 0 && k % 2 === 0 ? changed[i] : original[i];
                    ++writes;
                }
            }
            const elapsed = performance.now() - start;
            let preserved = 0, cursors = 0, dirty = 0, checksum = 0;
            for (let i = 0; i < inputs.length; ++i) {
                const input = inputs[i];
                const expected = i % 10 === 0 && n % 2 === 1 ? changed[i] : original[i];
                if (!input.isConnected || input.parentNode !== root || input.value !== expected ||
                    input.type !== (i % 20 < 10 ? 'text' : 'password'))
                    throw new Error('incorrect final form value at ' + i);
                if (i % 10 === 0) {
                    if (input.selectionStart !== expected.length || input.selectionEnd !== expected.length)
                        throw new Error('changed form value did not move cursor to end at ' + i);
                    ++cursors;
                } else {
                    if (input.selectionStart !== 1 || input.selectionEnd !== 4 ||
                        input.selectionDirection !== 'backward')
                        throw new Error('same form value did not preserve selection at ' + i);
                    ++preserved;
                }
                // Even an equal .value assignment must set the dirty value flag.
                const attribute = 'new-default-' + i;
                input.defaultValue = attribute;
                if (input.defaultValue !== attribute || input.getAttribute('value') !== attribute ||
                    input.value !== expected)
                    throw new Error('form value assignment did not set dirty flag at ' + i);
                ++dirty;
                checksum += input.value.length;
            }
            let propagated = 0;
            for (const input of clean) {
                input.defaultValue = 'updated-clean';
                if (!input.isConnected || input.value !== 'updated-clean' ||
                    input.getAttribute('value') !== 'updated-clean')
                    throw new Error('clean default value did not propagate');
                ++propagated;
            }
            return JSON.stringify([elapsed, inputs.length, writes, preserved, cursors,
                                   dirty, propagated, checksum]);
        };
        return 'ready';
    })(''' + str(count) + ')')
    if result != 'ready':
        raise RuntimeError(f'form values setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareFormValues({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, inputs, writes, preserved, cursors, dirty, clean, checksum = json.loads(result)
    changed_count = len(range(0, count, 10))
    expected = sum(len(f'changed-value-{i}' if i % 10 == 0 and iterations % 2 else f'original-{i}')
                   for i in range(count))
    if (inputs != count or writes != count * iterations or preserved != count - changed_count
            or cursors != changed_count or dirty != count or clean != 2 or checksum != expected
            or not page_ms >= 0):
        raise RuntimeError(f'invalid form values batch: {result}')
    return page_ms, elapsed


def editing_spaces(evaluate, count=4096):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        host.contentEditable = 'true';
        const prefix = 'x'.repeat(count) + '😀';
        const text = host.appendChild(document.createTextNode(prefix + 'z'));
        host.focus();
        const selection = getSelection();
        selection.collapse(text, prefix.length);
        let events = 0;
        host.addEventListener('input', () => ++events);
        const start = performance.now();
        for (let i = 0; i < 64; ++i) {
            if (!document.execCommand('insertText', false, ' ') ||
                !document.execCommand('insertText', false, 'a')) throw Error('insertion failed');
        }
        const elapsed = performance.now() - start;
        const valid = text.data === prefix + ' a'.repeat(64) + 'z' &&
            selection.isCollapsed && selection.anchorNode === text &&
            selection.anchorOffset === prefix.length + 128 && events === 128;
        host.remove();
        return JSON.stringify([elapsed, valid, events]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, valid, events = json.loads(result)
    if not valid:
        raise RuntimeError(f'invalid text, caret or input event count: {events}')
    return page_ms, elapsed


def editing_deletes(evaluate, count=8192):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        host.contentEditable = 'true';
        host.style.cssText = 'display:inline-block;white-space:pre;font:16px monospace';
        const prefix = 'é'.repeat(count);
        host.textContent = prefix + 'x'.repeat(64) + 'z';
        host.focus();
        const selection = getSelection();
        selection.collapse(host.firstChild, count + 64);
        let events = 0;
        host.oninput = e => { if (e.inputType === 'deleteContentBackward') ++events; };
        const width = host.offsetWidth;
        const start = performance.now();
        for (let i = 0; i < 64; ++i) {
            if (!document.execCommand('delete')) throw Error('delete failed ' + i);
        }
        const shrink = width - host.offsetWidth;
        const elapsed = performance.now() - start;
        const valid = shrink > 0 && events === 64 && host.textContent === prefix + 'z' &&
            selection.isCollapsed && selection.anchorNode === host.firstChild && selection.anchorOffset === count;
        host.remove();
        return JSON.stringify([elapsed, valid, shrink, events]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, valid, _, _ = json.loads(result)
    if not valid or not page_ms >= 0:
        raise RuntimeError(f'invalid deletion result: {result}')
    return page_ms, elapsed


def selection_font(evaluate, count=1024):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        host.contentEditable = 'true';
        host.innerHTML = '<span>p</span>'.repeat(count) +
            '<font face="monospace">abc</font><font face="serif">def</font>';
        host.focus();
        const selection = getSelection(), b = host.lastChild.firstChild, a = host.lastChild.previousSibling.firstChild;
        host.getBoundingClientRect();
        const start = performance.now();
        for (let i = 0; i < 64; ++i) {
            selection.setBaseAndExtent(i % 2 ? a : b, 1, b, 2);
            if (document.queryCommandValue('fontName') !== (i % 2 ? 'monospace' : 'serif')) throw Error('wrong font ' + i);
        }
        const elapsed = performance.now() - start;
        const valid = selection.toString() === 'bcde' && host.childNodes.length === count + 2;
        host.remove();
        return JSON.stringify([elapsed, valid]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, valid = json.loads(result)
    if not valid or not page_ms >= 0:
        raise RuntimeError(f'invalid selection font: {result}')
    return page_ms, elapsed


def unlink_selection(evaluate, count=2048):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const host = document.body.appendChild(document.createElement('div'));
        host.contentEditable = 'true';
        host.innerHTML = '<a href="#target">x</a>'.repeat(16) + '<span>y</span>'.repeat(count) + '<a href="#keep">z</a>';
        host.focus();
        const links = host.querySelectorAll('a'), selection = getSelection(), range = document.createRange();
        const start = performance.now();
        for (let i = 0; i < 16; ++i) {
            range.selectNode(links[i]);
            selection.removeAllRanges();
            selection.addRange(range);
            if (!document.execCommand('unlink') || links[i].isConnected) throw Error('failed unlink ' + i);
        }
        const elapsed = performance.now() - start;
        const valid = host.textContent === 'x'.repeat(16) + 'y'.repeat(count) + 'z' &&
            host.querySelectorAll('a').length === 1 && host.lastChild === links[16] && links[16].getAttribute('href') === '#keep';
        host.remove();
        return JSON.stringify([elapsed, valid]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, valid = json.loads(result)
    if not valid or not page_ms >= 0:
        raise RuntimeError(f'invalid unlink selection: {result}')
    return page_ms, elapsed


def article_edits(evaluate, count=96):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const article = document.body.appendChild(document.createElement('article'));
        article.contentEditable = 'true';
        const edits = [];
        for (let i = 1; i <= count; ++i) {
            const p = article.appendChild(document.createElement('p'));
            p.textContent = `Day ${i}: At dawn, crew ${i} crossed the estuary by ferry. ` +
                'Near the café they recorded water levels and mapped the reed beds before sunset.';
            for (const phrase of ['reed beds', 'water levels', 'estuary', `crew ${i}`]) {
                const offset = p.firstChild.data.indexOf(phrase);
                edits.push([p.firstChild, offset, offset + phrase.length]);
            }
        }
        article.focus();
        if (!article.isContentEditable || document.activeElement !== article)
            throw Error('article did not receive editing focus');
        const selection = getSelection();
        const start = performance.now();
        for (const [text, from, to] of edits) {
            selection.setBaseAndExtent(text, from, text, to);
            const mark = document.createElement('mark');
            mark.appendChild(selection.getRangeAt(0).cloneContents());
            text.splitText(to);
            const middle = text.splitText(from);
            text.parentNode.replaceChild(mark, middle);
            selection.setBaseAndExtent(mark.firstChild, 0, mark.firstChild, to - from);
            if (selection.anchorNode !== mark.firstChild || selection.anchorOffset !== 0 ||
                selection.focusNode !== mark.firstChild || selection.focusOffset !== to - from)
                throw Error('incorrect selection after highlighting');
        }
        const elapsed = performance.now() - start;
        const last = article.lastChild.querySelector('mark').firstChild;
        const check = [elapsed, article.innerHTML, selection.rangeCount, selection.toString(),
            selection.anchorNode === last, selection.anchorOffset, selection.focusNode === last, selection.focusOffset];
        selection.removeAllRanges();
        article.remove();
        return JSON.stringify(check);
    })(''' + str(count) + ')')
    page_ms, html, *selection = json.loads(result)
    expected = ''.join(
        f'<p>Day {i}: At dawn, <mark>crew {i}</mark> crossed the <mark>estuary</mark> by ferry. '
        'Near the café they recorded <mark>water levels</mark> and mapped the <mark>reed beds</mark> before sunset.</p>'
        for i in range(1, count + 1))
    phrase = f'crew {count}'
    if (html != expected or json.dumps(selection) != json.dumps([1, phrase, True, 0, True, len(phrase)])
            or not (page_ms > 0 or (count == 8 and page_ms == 0))):
        raise RuntimeError(f'invalid article: markup={html == expected}, selection={selection}, ms={page_ms}')
    return page_ms, (time.perf_counter() - start) * 1000


def range_clone(evaluate, warmup=False):
    start = time.perf_counter()
    result = evaluate('''(warmup => {
        const root = document.createElement('div');
        for (let i = 0; i < 2048; ++i) {
            const child = document.createElement('b');
            child.textContent = String(i);
            root.appendChild(child);
        }
        const range = document.createRange(), left = root.childNodes[1024], right = left.nextSibling;
        range.setStart(root, 1024);
        range.setEnd(root, 1026);
        const saved = range.cloneRange();
        let copy, calls = 0, batch = warmup ? 2 : 8, ms;
        const start = performance.now();
        do {
            for (let i = 0; i < batch; ++i) copy = range.cloneContents();
            calls += batch;
            ms = performance.now() - start;
            batch *= 2;
        } while (!warmup && ms < 30 && calls < 1000000);

        function check(offset) {
            for (const r of [range, saved]) {
                if (r.startContainer !== root || r.endContainer !== root ||
                    r.startOffset !== offset || r.endOffset !== offset + 2)
                    throw Error('wrong live clone boundaries');
            }
            if (root.childNodes[offset] !== left || left.nextSibling !== right ||
                left.textContent !== '1024' || right.textContent !== '1025')
                throw Error('clone changed source');
        }
        check(1024);
        if (copy.childNodes.length !== 2 || copy.firstChild === left || copy.lastChild === right ||
            copy.firstChild.outerHTML !== '<b>1024</b>' || copy.lastChild.outerHTML !== '<b>1025</b>')
            throw Error('wrong clone order or identity');
        copy.firstChild.firstChild.data = 'changed';
        root.insertBefore(document.createElement('i'), root.firstChild);
        check(1025);
        const edge = right.nextSibling;
        range.setStart(left.firstChild, 2);
        range.setEnd(edge.firstChild, 3);
        const box = document.createElement('div');
        box.appendChild(range.cloneContents());
        if (box.innerHTML !== '<b>24</b><b>1025</b><b>102</b>') throw Error('wrong partial edges');
        range.setEnd(root, 1027);
        box.textContent = '';
        box.appendChild(range.cloneContents());
        if (box.innerHTML !== '<b>24</b><b>1025</b>') throw Error('wrong partial start');
        return JSON.stringify([ms, calls]);
    })(''' + json.dumps(warmup) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    ms, calls = json.loads(result)
    if not warmup and not ms >= 30:
        raise RuntimeError(f'invalid range clone batch: {result}')
    return ms, elapsed, ms * 1000 / calls, calls


def range_clone_rss(evaluate, warmup=False):
    if warmup:
        evaluate('''(() => {
            const root = document.createElement('div');
            for (let i = 0; i < 2048; ++i) {
                const child = document.createElement('b');
                child.textContent = String(i);
                root.appendChild(child);
            }
            const range = document.createRange(), left = root.childNodes[1024], right = left.nextSibling;
            range.setStart(root, 1024);
            range.setEnd(root, 1026);
            const copies = [];
            window.keepClones = count => {
                const start = performance.now();
                for (let i = 0; i < count; ++i) copies.push(range.cloneContents());
                return performance.now() - start;
            };
            window.checkClones = () => {
                if (range.startContainer !== root || range.endContainer !== root ||
                    range.startOffset !== 1024 || range.endOffset !== 1026 ||
                    root.childNodes.length !== 2048 || root.childNodes[1024] !== left ||
                    left.nextSibling !== right || left.outerHTML !== '<b>1024</b>' ||
                    right.outerHTML !== '<b>1025</b>') throw Error('wrong source or boundaries');
                const seen = new Set([left, right, left.firstChild, right.firstChild]);
                for (const copy of copies) {
                    if (copy.nodeType !== 11 || copy.childNodes.length !== 2 ||
                        copy.firstChild.outerHTML !== '<b>1024</b>' ||
                        copy.lastChild.outerHTML !== '<b>1025</b>') throw Error('wrong clone order');
                    for (const node of [copy, copy.firstChild, copy.lastChild,
                                        copy.firstChild.firstChild, copy.lastChild.firstChild]) {
                        if (seen.has(node)) throw Error('reused clone node');
                        seen.add(node);
                    }
                }
                return copies.length;
            };
            keepClones(2);
            if (checkClones() !== 2) throw Error('wrong warmup count');
            copies.length = 0;
            return 'ready';
        })()''')
        return
    start = time.perf_counter()
    ms = evaluate('keepClones(8192)')
    return float(ms), (time.perf_counter() - start) * 1000


def range_delete(evaluate, count=2048):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const parent = document.createDocumentFragment();
        for (let i = 0; i < count; ++i) parent.appendChild(document.createTextNode(String(i)));
        const range = document.createRange(), tail = parent.lastChild;
        const start = performance.now();
        for (let i = 0; i < 16; ++i) {
            range.setStart(parent, 1);
            range.setEnd(parent, 3);
            range.deleteContents();
            if (!range.collapsed || range.startContainer !== parent || range.startOffset !== 1 ||
                parent.firstChild.nextSibling.data !== String(3 + i * 2)) throw Error('wrong deletion');
        }
        const elapsed = performance.now() - start;
        return JSON.stringify([elapsed, parent.childNodes.length, parent.firstChild.data, tail === parent.lastChild]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, *check = json.loads(result)
    if check != [count - 32, '0', True]:
        raise RuntimeError(f'invalid range deletion: {result}')
    return page_ms, elapsed


def range_delete_middle(evaluate, fragments=32):
    start = time.perf_counter()
    result = evaluate('''(fragments => {
        const jobs = [], offset = 256, deletes = 320;
        for (let f = 0; f < fragments; ++f) {
            const parent = document.createDocumentFragment();
            let anchor;
            for (let i = 0; i < 1024; ++i) {
                const node = parent.appendChild(document.createTextNode(String(i)));
                if (i === offset - 1) anchor = node;
            }
            jobs.push({parent, anchor, range: document.createRange(), tail: parent.lastChild});
        }
        const start = performance.now();
        for (const {parent, anchor, range} of jobs) {
            for (let i = 1; i <= deletes; ++i) {
                range.setStart(parent, offset);
                range.setEnd(parent, offset + 2);
                range.deleteContents();
                if (!range.collapsed || range.startContainer !== parent || range.endContainer !== parent ||
                    range.startOffset !== offset || range.endOffset !== offset ||
                    anchor.nextSibling.data !== String(offset + 2 * i)) throw Error('wrong deletion');
            }
        }
        const elapsed = performance.now() - start;
        let total = 0;
        for (const {parent, tail} of jobs) {
            let n = 0;
            for (let node = parent.firstChild; node; node = node.nextSibling, ++n) {
                if (node.data !== String(n < offset ? n : n + 2 * deletes)) throw Error('wrong order');
            }
            if (n !== 384 || parent.childNodes.length !== n || parent.lastChild !== tail)
                throw Error('wrong survivors');
            total += n;
        }
        return JSON.stringify([elapsed, total]);
    })(''' + str(fragments) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, total = json.loads(result)
    if total != fragments * 384:
        raise RuntimeError(f'invalid range deletion: {result}')
    return page_ms, elapsed


def range_tail(evaluate, count=4096):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const parent = document.createDocumentFragment();
        for (let i = 0; i < count; ++i) parent.append('x');
        const range = document.createRange();
        range.selectNodeContents(parent);
        const start = performance.now();
        for (let i = count; i; --i) {
            parent.lastChild.remove();
            if (range.endOffset !== i - 1) throw Error('stale endpoint at ' + i);
        }
        return JSON.stringify([performance.now() - start, parent.childNodes.length,
            range.collapsed && range.startContainer === parent && range.startOffset === 0]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, remaining, collapsed = json.loads(result)
    if remaining or not collapsed or not page_ms >= 0:
        raise RuntimeError(f'invalid tail removal: {result}')
    return page_ms, elapsed


RANGE_BATCHES = dict(empty=512, emptyText=32768, emptyEnd=512, one=512, middle=512,
                     edge=8192, tail=512, same=32768, adjacent=8192, all=64, cross=64)

RANGE_FIXTURE = r'''(() => {
    const root = document.createElement('div'), texts = [], parts = [], cases = {};
    function add(key, start, from, end, to, expected) {
        const range = document.createRange();
        range.setStart(start, from);
        range.setEnd(end, to);
        if (range.toString() !== expected || range.collapsed !== key.startsWith('empty'))
            throw Error('incorrect range: ' + key);
        cases[key] = [range, expected];
    }
    for (let i = 0; i < 4096; i++) {
        const span = root.appendChild(document.createElement('span'));
        const part = i % 2 ? 'β中🚀e\u0301' : 'A🚀éZ';
        parts.push(part);
        texts.push(span.appendChild(document.createTextNode(part)));
    }
    add('all', root, 0, root, 4096, parts.join(''));
    add('cross', texts[0], 2, texts[4095], 3, parts.join('').slice(2, -3));
    for (const [key, i] of [['edge', 0], ['middle', 2048], ['tail', 4094]])
        add(key, root, i, root, i + 2, parts[i] + parts[i + 1]);
    add('adjacent', texts[2048], 3, texts[2049], 2, 'éZβ中');
    add('same', texts[2048], 1, texts[2048], 3, '🚀');
    add('empty', root, 2048, root, 2048, '');

    const f = document.createDocumentFragment(), a = f.appendChild(document.createTextNode('x🚀'));
    const c = f.appendChild(document.createComment('skip')), b = f.appendChild(document.createElement('b'));
    b.appendChild(document.createTextNode('\ud800!'));
    b.appendChild(document.createTextNode('中'));
    f.appendChild(document.createTextNode('outside'));
    add('partial', a, 2, b, 1, '\ude80\ud800!');
    add('comment', c, 1, c, 4, '');
    add('stop', f, 1, f, 3, '\ud800!中');
    add('outside', f, 2, b.firstChild, 1, '\ud800');
    add('split', a, 1, a, 2, '\ud83d');
    const unique = document.createElement('div');
    for (const digit of '0123456789') unique.appendChild(document.createTextNode(digit));
    add('reverse', unique, 6, unique, 8, '67');
    add('forward', unique, 1, unique, 4, '123');
    add('climb', b, 2, f, 4, 'outside');
    add('before', f, 0, b, 0, 'x🚀');
    add('emptyText', a, 2, a, 2, '');
    add('emptyComment', c, 2, c, 2, '');
    add('emptyEnd', root, 4096, root, 4096, '');
    add('equalOffsets', texts[0], 1, texts[1], 1, '🚀éZβ');
    add('one', root, 2048, root, 2049, 'A🚀éZ');

    globalThis.runRange = (key, batch) => {
        const [range, expected] = cases[key];
        for (let i = 0; i < 10; i++)
            if (range.toString() !== expected) throw Error('warmup: ' + key);
        let units = 0, hits = 0, calls = 0, ms = 0;
        const start = performance.now();
        do {
            for (let i = 0; i < batch; i++) {
                const value = range.toString();
                units += value.length;
                hits += Number(value === expected);
            }
            calls += batch;
            ms = performance.now() - start;
            batch *= 2;
        } while (ms < 30 && calls < 4000000);
        if (hits !== calls || units !== calls * expected.length || !(ms >= 30))
            throw Error('invalid range batch: ' + key);
        return JSON.stringify([ms, calls]);
    };
    return Object.keys(cases).length;
})()'''


def range_strings(evaluate, offset):
    keys = list(RANGE_BATCHES)
    times = {}
    start = time.perf_counter()
    for key in keys[offset:] + keys[:offset]:
        ms, calls = json.loads(evaluate(f'runRange("{key}", {RANGE_BATCHES[key]})'))
        times[key] = ms, ms * 1000 / calls
    elapsed = (time.perf_counter() - start) * 1000
    return sum(ms for ms, _ in times.values()), elapsed, *(times[k][1] for k in keys)


NODE_BATCHES = {
    'node-contains': dict(self=(10000, True), parent=(10000, True), leaf=(10000, False),
                          connectivity=(10000, False), sameTree=(10000, False), deepHit=(10000, True)),
    'node-equality': dict(identity=(50000, True), leafIdentity=(500000, True),
                          distinct=(12000, True), early=(120000, False), late=(12000, False)),
}

NODE_FIXTURE = '''(contains => {
    const el = tag => document.createElement(tag);
    let cases;
    if (contains) {
        const root = el('div'), leaf = el('div'), other = el('div'), detached = el('div');
        document.body.append(root, leaf, other);
        other.append(el('div'));
        function chain(node) {
            for (let i = 0; i < 512; ++i) node = node.appendChild(el('div'));
            return node;
        }
        const deep = chain(root), free = chain(detached);
        if (!deep.isConnected || free.isConnected || !other.hasChildNodes() || leaf.hasChildNodes())
            throw Error('unexpected containment fixture');
        cases = {self: [deep, deep], parent: [deep.parentNode, deep], leaf: [leaf, deep],
                 connectivity: [other, free], sameTree: [other, deep], deepHit: [root, deep]};
    } else {
        const root = el('section');
        for (let i = 0; i < 16; ++i) {
            const card = root.appendChild(el('article'));
            for (const [key, value] of Object.entries({'class': 'product featured', 'data-sku': 'A' + i,
                    lang: 'en', 'aria-label': 'Canvas bag', 'data-price': '29.95', 'data-stock': '12',
                    title: 'Canvas bag in blue', 'data-size': 'medium'})) card.setAttribute(key, value);
            for (const [tag, text] of [['h2', 'Canvas bag ' + i], ['p', 'Blue, medium'], ['button', 'Add to cart']])
                card.appendChild(el(tag)).textContent = text;
        }
        const copy = root.cloneNode(true), early = root.cloneNode(true), late = root.cloneNode(true);
        early.firstChild.firstChild.firstChild.data = 'Canvas bag X';
        late.lastChild.lastChild.firstChild.data = 'Add to list';
        const leaf = root.firstChild.cloneNode(false);
        if (root === copy || copy.childNodes.length !== 16 || leaf.attributes.length !== 8 || leaf.hasChildNodes())
            throw Error('unexpected equality fixture');
        cases = {identity: [root, root], leafIdentity: [leaf, leaf], distinct: [root, copy],
                 early: [root, early], late: [root, late]};
    }
    window.runNodeQuery = (name, calls) => {
        const [a, b] = cases[name];
        let hits = 0;
        const start = performance.now();
        if (contains) {
            for (let i = 0; i < calls; ++i) hits += a.contains(b);
        } else {
            for (let i = 0; i < calls; ++i) hits += a.isEqualNode(b);
        }
        return JSON.stringify([performance.now() - start, hits]);
    };
    return JSON.stringify(Object.keys(cases));
})'''


def node_queries(evaluate, workload, offset, warmup=False):
    cases = NODE_BATCHES[workload]
    keys = list(cases)
    times = {}
    start = time.perf_counter()
    for key in keys[offset:] + keys[:offset]:
        calls, expected = cases[key]
        if warmup:
            calls = 2000 if workload == 'node-contains' else 256
        ms, hits = json.loads(evaluate(f'runNodeQuery("{key}", {calls})'))
        if hits != calls * expected or not ms >= 0:
            raise RuntimeError(f'invalid {key} batch: {hits} hits in {ms} ms')
        times[key] = ms
    elapsed = (time.perf_counter() - start) * 1000
    return sum(times.values()), elapsed, *(times[key] for key in keys)


def range_order(evaluate, count=4096):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const parent = document.createDocumentFragment();
        for (let i = 0; i < count; i++) parent.appendChild(document.createTextNode('x'));
        const a = document.createRange(), b = document.createRange();
        a.setStart(parent.lastChild, 0);
        b.setStart(parent.lastChild, 0);
        let correct = 0;
        const start = performance.now();
        for (let i = 0; i < 256; i++) {
            b.setStart(b.startContainer.previousSibling, 0);
            correct += a.compareBoundaryPoints(0, b) === 1;
            correct += b.compareBoundaryPoints(0, a) === -1;
        }
        const elapsed = performance.now() - start;
        parent.appendChild(b.startContainer);
        b.setStart(parent.lastChild, 0);
        if (a.compareBoundaryPoints(0, b) !== -1) throw Error('stale sibling order');
        return JSON.stringify([elapsed, correct]);
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, correct = json.loads(result)
    if correct != 512:
        raise RuntimeError(f'invalid range order: {result}')
    return page_ms, elapsed


def editable_reads(evaluate, iterations=16384):
    start = time.perf_counter()
    result = evaluate('''(iterations => {
        const root = document.querySelector('main').appendChild(document.createElement('div'));
        try {
            root.contentEditable = 'true';
            let leaf = root;
            for (let i = 0; i < 64; ++i) leaf = leaf.appendChild(document.createElement('div'));
            const barrier = root.firstChild;
            const start = performance.now();
            let hits = 0;
            for (let i = 0; i < iterations; ++i) {
                if (i % 1024 === 0) barrier.contentEditable = i % 2048 ? 'false' : 'inherit';
                const editable = leaf.isContentEditable;
                if (editable !== (i % 2048 < 1024)) throw Error('stale contenteditable at ' + i);
                hits += editable;
            }
            const elapsed = performance.now() - start;
            barrier.removeAttribute('contenteditable');
            if (!leaf.isContentEditable) throw Error('missing inherited editability');
            root.parentNode.appendChild(barrier);
            try {
                if (leaf.isContentEditable) throw Error('editability survived reparenting');
            } finally {
                barrier.remove();
            }
            return JSON.stringify([elapsed, hits]);
        } finally {
            root.remove();
        }
    })(''' + str(iterations) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, hits = json.loads(result)
    if hits != iterations // 2 or not page_ms >= 0:
        raise RuntimeError(f'invalid editability batch: {result}')
    return page_ms, elapsed


def block_layout(evaluate, iterations=128, wide=False):
    start = time.perf_counter()
    result = evaluate('''((iterations, branches, depth) => {
        const root = document.querySelector('main').appendChild(document.createElement('div'));
        try {
            const leaves = [];
            for (let i = 0; i < branches; ++i) {
                let node = root;
                for (let j = 0; j < depth; ++j) {
                    node.appendChild(document.createElement('div')).style.height = '1px';
                    node = node.appendChild(document.createElement('div'));
                    node.style.paddingLeft = '1px';
                }
                node.style.height = '3px';
                leaves.push(node);
            }
            const check = width => {
                if (root.offsetHeight !== branches * (depth + 3)) throw Error('block height');
                for (const leaf of leaves)
                    if (leaf.offsetWidth !== width - depth + 1) throw Error('block width');
            };
            root.style.width = '480px';
            check(480);
            const start = performance.now();
            for (let i = 0; i < iterations; ++i) {
                const width = 481 + i % 32;
                root.style.width = width + 'px';
                check(width);
            }
            return JSON.stringify([performance.now() - start, leaves.length, root.childElementCount]);
        } finally {
            root.remove();
        }
    })(''' + str(iterations) + (', 8, 12)' if wide else ', 1, 48)'))
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, leaves, children = json.loads(result)
    if leaves != (8 if wide else 1) or children != 2 * leaves or not page_ms >= 0:
        raise RuntimeError(f'invalid block layout batch: {result}')
    return page_ms, elapsed


def form_validity(evaluate, iterations=2048, count=256):
    start = time.perf_counter()
    result = evaluate('''((iterations, count) => {
        const form = document.createElement('form');
        const fieldset = form.appendChild(document.createElement('fieldset'));
        document.querySelector('main').appendChild(form);
        try {
            const inputs = [];
            for (let i = 0; i < count; ++i) {
                const input = document.createElement('input');
                input.type = 'text';
                input.required = i < 2;
                input.value = 'initial-' + i;
                fieldset.appendChild(input);
                if (!input.isConnected || input.form !== form || !input.matches(':valid'))
                    throw Error('incorrect form validity setup at ' + i);
                inputs.push(input);
            }
            const input = inputs[0], second = inputs[1];
            const values = Array.from({length: iterations}, (_, i) => 'edited-' + i);
            const check = (firstValid, secondValid, phase) => {
                const valid = firstValid && secondValid;
                if (form.matches(':valid') !== valid || fieldset.matches(':valid') !== valid ||
                    input.matches(':valid') !== firstValid || second.matches(':valid') !== secondValid ||
                    form.matches(':invalid') !== !valid || fieldset.matches(':invalid') !== !valid ||
                    input.matches(':invalid') !== !firstValid || second.matches(':invalid') !== !secondValid)
                    throw Error('incorrect form validity: ' + phase);
            };
            check(true, true, 'initial');
            let edits = 0;
            const start = performance.now();
            for (const value of values) {
                input.value = value;
                if (input.value !== value || !form.matches(':valid') ||
                    !fieldset.matches(':valid') || !input.matches(':valid'))
                    throw Error('incorrect valid value edit at ' + edits);
                ++edits;
            }
            const elapsed = performance.now() - start;
            input.value = '';
            check(false, true, 'first invalid');
            second.value = '';
            check(false, false, 'both invalid');
            input.value = 'restored-first';
            check(true, false, 'one restored');
            second.value = 'restored-second';
            check(true, true, 'both restored');
            return JSON.stringify([elapsed, inputs.length, edits]);
        } finally {
            form.remove();
        }
    })(''' + str(iterations) + ', ' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, inputs, edits = json.loads(result)
    if inputs != count or edits != iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid form validity batch: {result}')
    return page_ms, elapsed


def form_checks(evaluate, iterations=256):
    start = time.perf_counter()
    result = evaluate('''(iterations => {
        const form = document.querySelector('main').appendChild(document.createElement('form'));
        try {
            let parent = form;
            for (let i = 0; i < 12; ++i) parent = parent.appendChild(document.createElement('div'));
            for (let i = 0; i < 128; ++i) {
                const input = parent.appendChild(document.createElement('input'));
                input.required = true;
                input.value = 'entry-' + i;
            }
            const first = form.elements[0], last = form.elements[127];
            if (form.elements.length !== 128 || first === last) throw Error('wrong controls');
            let events = 0, wrong = 0;
            form.addEventListener('invalid', event => {
                if (!event.cancelable || event.bubbles || event.target !== (events % 2 ? last : first)) ++wrong;
                ++events;
                event.preventDefault();
            }, true);
            const measure = expected => {
                let valid = 0;
                const start = performance.now();
                for (let i = 0; i < iterations; ++i) valid += form.checkValidity();
                const elapsed = performance.now() - start;
                if (valid !== (expected ? iterations : 0) || events !== (expected ? 0 : 2 * iterations) || wrong)
                    throw Error('wrong validity or invalid event sequence');
                return elapsed;
            };
            const valid = measure(true);
            first.value = last.value = '';
            const invalid = measure(false);
            first.disabled = true;
            last.value = 'fixed';
            if (!form.checkValidity() || events !== 2 * iterations) throw Error('stale validation');
            return JSON.stringify([valid, invalid]);
        } finally { form.remove(); }
    })(''' + str(iterations) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    valid, invalid = json.loads(result)
    if not (valid >= 0 and invalid >= 0):
        raise RuntimeError(f'invalid form check timing: {result}')
    return valid + invalid, elapsed, valid, invalid


def textarea_values(evaluate, iterations=200):
    # Seed via defaultValue so the first equal write must set the dirty flag.
    result = evaluate(r'''(() => {
        const value = ('x'.repeat(63) + '\n').repeat(1024);
        const area = document.createElement('textarea');
        area.defaultValue = value;
        area.setSelectionRange(61, 67, 'backward');
        const preserved = t => t.selectionStart === 61 && t.selectionEnd === 67 &&
                               t.selectionDirection === 'backward';
        if (area.value !== value || !preserved(area))
            throw new Error('incorrect textarea setup');

        // Exercise normalization and changed writes separately from the timed control.
        const control = document.createElement('textarea');
        control.defaultValue = 'clean';
        control.defaultValue = value;
        if (control.value !== value) throw new Error('clean textarea did not update');
        control.setSelectionRange(61, 67, 'backward');
        control.value = value.replaceAll('\n', '\r\n');
        if (control.value !== value || !preserved(control))
            throw new Error('CRLF textarea write changed the API value or selection');
        const changed = value.slice(0, -1) + 'y';
        control.value = changed;
        if (control.value !== changed || control.selectionStart !== changed.length ||
            control.selectionEnd !== changed.length)
            throw new Error('changed textarea write did not update value and cursor');

        window.compareTextareaValues = n => {
            let writes = 0;
            const start = performance.now();
            for (; writes < n; ++writes) area.value = value;
            const elapsed = performance.now() - start;
            if (area.value !== value || !preserved(area))
                throw new Error('equal textarea write changed the value or selection');
            area.defaultValue = 'new default';
            if (area.defaultValue !== 'new default' || area.value !== value)
                throw new Error('equal textarea write did not set the dirty flag');
            return JSON.stringify([elapsed, writes, value.length]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'textarea values setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareTextareaValues({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, writes, size = json.loads(result)
    if writes != iterations or size != 65536 or not page_ms >= 0:
        raise RuntimeError(f'invalid textarea values batch: {result}')
    return page_ms, elapsed


def parse_entities(evaluate, warmup=False, *, tag='textarea', siblings=1):
    count = 1 if warmup else 16 if tag == 'textarea' else 128
    repeats = 16 if warmup else 1024
    start = time.perf_counter()
    result = evaluate('''((tag, siblings, count, repeats) => {
        const expected = 'aé🙂中©'.repeat(repeats / siblings);
        const source = 'aé&#x1F642;中&copy;'.repeat(repeats / siblings);
        const markup = `<${tag}>${source}</${tag}>`.repeat(siblings);
        const hosts = Array.from({length: count}, () => document.createElement('section'));
        const start = performance.now();
        for (const host of hosts) host.innerHTML = markup;
        const elapsed = performance.now() - start;
        let nodes = 0, units = 0;
        for (const host of hosts) {
            if (host.childNodes.length !== siblings) throw Error('wrong sibling count');
            for (const el of host.children) {
                if (el.localName !== tag || el.childNodes.length !== 1 ||
                    el.firstChild.nodeType !== 3 || el.firstChild.data !== expected)
                    throw Error('wrong decoded text');
                if (tag === 'textarea' && (el.defaultValue !== expected || el.value !== expected ||
                    el.textLength !== expected.length || el.selectionStart !== 0 || el.selectionEnd !== 0))
                    throw Error('wrong textarea state');
                nodes++;
                units += el.firstChild.length;
            }
        }
        window.entityHosts = hosts;
        return JSON.stringify([elapsed, nodes, units]);
    })''' + f'("{tag}", {siblings}, {count}, {repeats})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, nodes, units = json.loads(result)
    if nodes != count * siblings or units != count * repeats * 6 or not (page_ms > 0 or warmup and page_ms == 0):
        raise RuntimeError(f'invalid entity parse: {result}')
    return page_ms, elapsed


def fractional(evaluate, iterations=250000, *, offset=0, rotating=False):
    if rotating:
        setup = 'const rects = Array.from({length: 8}, () => new DOMRect());'
        select = 'const rect = rects[i % 8];'
        final = 'rects.map(rect => rect.x)'
    else:
        setup = 'const rect = new DOMRect();'
        select = ''
        final = 'rect.x'
    result = evaluate('''(() => {
        %s
        window.compareFractional = (n, offset) => {
            let sum = 0;
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                %s
                rect.x = offset + i + 0.25;
                sum += rect.x;
            }
            const elapsed = performance.now() - start;
            return JSON.stringify([elapsed, sum, %s]);
        };
        return 'ready';
    })()''' % (setup, select, final))
    if result != 'ready':
        raise RuntimeError(f'fractional setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareFractional({iterations}, {offset})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, total, last = json.loads(result)
    expected = iterations * (offset + 0.25) + iterations * (iterations - 1) // 2
    expected_last = offset + iterations - 1 + 0.25
    if rotating:
        expected_last = [offset + range(slot, iterations, 8)[-1] + 0.25 if slot < iterations else 0
                         for slot in range(8)]
    if total != expected or last != expected_last or not page_ms >= 0:
        raise RuntimeError(f'invalid fractional batch: {result}')
    return page_ms, elapsed


def pattern_values(evaluate, iterations=20000):
    result = evaluate('''(() => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('pattern values requires an empty main');
        const input = document.createElement('input');
        input.type = 'text';
        input.pattern = '[A-Z]{2}[0-9]{4}';
        root.appendChild(input);
        if (!input.isConnected) throw new Error('disconnected pattern input');
        const validity = input.validity;
        const values = ['A', 'AB', 'AB1', 'AB12', 'AB123', 'AB1234',
                        'AB1234X', 'AB1234', 'AB123', ''];
        window.comparePatternValues = n => {
            let mismatches = 0;
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                input.value = values[i % values.length];
                mismatches += validity.patternMismatch;
            }
            const elapsed = performance.now() - start;
            return JSON.stringify([elapsed, mismatches]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'pattern values setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.comparePatternValues({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, mismatches = json.loads(result)
    # Only the two complete matches and the empty value pass each cycle.
    expected = sum(i % 10 not in (5, 7, 9) for i in range(iterations))
    if mismatches != expected or not page_ms >= 0:
        raise RuntimeError(f'invalid pattern values batch: {result}, expected {expected} mismatches')
    return page_ms, elapsed


def form_names(evaluate, iterations=8192):
    start = time.perf_counter()
    result = evaluate('''(iterations => {
        const root = document.querySelector('main');
        const form = root.appendChild(document.createElement('form'));
        const add = name => {
            const input = document.createElement('input');
            input.name = name;
            return form.appendChild(input);
        };
        try {
            for (let i = 0; i < 256; ++i) add('benchOther' + i);
            const singleton = add('benchSingle');
            const first = add('benchDuplicate'), second = add('benchDuplicate');
            const checkGroup = (a, b) => {
                const group = form['benchDuplicate'];
                return group !== undefined && group.length === 2 &&
                    group[0] === a && group[1] === b && group[2] === undefined;
            };
            if (form['benchSingle'] !== singleton || form['benchMissing'] !== undefined ||
                !checkGroup(first, second)) throw Error('incorrect form name setup');
            let matches = 0;
            const start = performance.now();
            for (let i = 0; i < iterations; ++i) {
                matches += form['benchSingle'] === singleton;
                matches += form['benchMissing'] === undefined;
                matches += checkGroup(first, second);
            }
            const elapsed = performance.now() - start;
            const missing = add('benchMissing');
            if (form['benchMissing'] !== missing) throw Error('stale missing form name');
            missing.remove();
            if (form['benchMissing'] !== undefined) throw Error('removed form name');
            form.appendChild(first);
            if (!checkGroup(second, first)) throw Error('stale duplicate order');
            second.remove();
            if (form['benchDuplicate'] !== first) throw Error('duplicate did not become singleton');
            first.remove();
            if (form['benchDuplicate'] !== undefined) throw Error('duplicate did not disappear');
            singleton.remove();
            const replacement = add('benchSingle');
            if (form['benchSingle'] !== replacement) throw Error('stale singleton identity');
            return JSON.stringify([elapsed, matches]);
        } finally {
            form.remove();
        }
    })(''' + str(iterations) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != iterations * 3 or not page_ms >= 0:
        raise RuntimeError(f'invalid form name reads: {result}')
    return page_ms, elapsed


def named_controls(evaluate, nodes=5000):
    start = time.perf_counter()
    result = evaluate('''(nodes => {
        const root = document.querySelector('main');
        const expected = [];
        for (let i = 0; i < nodes; ++i) {
            const node = document.createElement(i % 10 ? 'span' : 'input');
            if (i % 10 === 0) {
                node.type = 'checkbox';
                node.name = 'selected';
                node.checked = expected.length % 2 === 0;
                expected.push(node);
            }
            root.appendChild(node);
        }
        const group = document.getElementsByName('selected');
        const start = performance.now();
        for (let pass = 0; pass < 3; ++pass) {
            let checked = 0;
            for (let i = 0; i < group.length; ++i) {
                const item = group.item(i);
                if (item !== expected[i]) throw Error('wrong group order');
                checked += item.checked;
            }
            if (group.length !== expected.length || checked !== Math.ceil(expected.length / 2))
                throw Error('wrong checkbox count');
        }
        const elapsed = performance.now() - start;
        expected[0].name = 'removed';
        if (group[0] !== expected[1] || group.length !== expected.length - 1)
            throw Error('stale group');
        root.textContent = '';
        if (group.length || group.item(0) !== null) throw Error('retained controls');
        return elapsed;
    })(''' + str(nodes) + ')')
    return float(result), (time.perf_counter() - start) * 1000


def document_title(evaluate, reads=512):
    start = time.perf_counter()
    result = evaluate('''(reads => {
        const root = document.querySelector('main');
        root.innerHTML = '<div></div>'.repeat(4096);
        const title = document.createElement('title');
        title.textContent = 'late';
        function read(expected) {
            const start = performance.now();
            for (let i = 0; i < reads; ++i) {
                if (i % 32 === 0) root.setAttribute('data-state', i);
                if (document.title !== expected) throw Error('stale document title');
            }
            return performance.now() - start;
        }
        let total = read('');
        root.appendChild(title);
        total += read('late');
        document.head.prepend(title);
        title.firstChild.data = ' early  title ';
        total += read('early title');
        title.remove();
        if (document.title !== '') throw Error('removed title');
        root.textContent = '';
        return total;
    })(''' + str(reads) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms = float(result)
    if not page_ms >= 0:
        raise RuntimeError(f'invalid title timing: {result}')
    return page_ms, elapsed


def document_names(evaluate, count=1024):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const root = document.querySelector('main');
        const names = Array.from({length: count}, (_, i) => 'benchForm' + i);
        root.innerHTML = names.map(name => '<form name="' + name + '"></form>').join('');
        const check = keys => {
            const actual = keys.filter(key => key.startsWith('benchForm'));
            if (actual.length !== count || actual.some((key, i) => key !== names[i]))
                throw Error('missing or out-of-order document names');
        };
        check(Object.getOwnPropertyNames(document));
        const results = new Array(8);
        const start = performance.now();
        for (let i = 0; i < results.length; ++i)
            results[i] = Object.getOwnPropertyNames(document);
        const elapsed = performance.now() - start;
        for (const keys of results) check(keys);
        root.appendChild(root.firstChild);
        names.push(names.shift());
        check(Object.getOwnPropertyNames(document));
        root.textContent = '';
        return elapsed;
    })(''' + str(count) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms = float(result)
    if not page_ms >= 0:
        raise RuntimeError(f'invalid document enumeration timing: {result}')
    return page_ms, elapsed


def explicit_labels(evaluate, iterations=2048):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const root = document.querySelector('main');
        root.innerHTML = '<div>other</div>'.repeat(2048);
        const first = root.appendChild(document.createElement('label'));
        const second = root.appendChild(document.createElement('label'));
        const input = root.appendChild(document.createElement('input'));
        first.htmlFor = 'first-control';
        second.htmlFor = 'second-control';
        input.id = first.htmlFor;
        const labels = input.labels;
        const start = performance.now();
        for (let i = 0; i < count; ++i) {
            const expected = i % 128 < 64 ? second : first;
            if (i % 64 === 0) input.id = expected.htmlFor;
            if (labels.length !== 1 || labels.item(0) !== expected)
                throw Error('wrong explicit label at ' + i);
        }
        const elapsed = performance.now() - start;
        second.htmlFor = input.id;
        root.prepend(second);
        if (labels.length !== 2 || labels.item(0) !== second || labels.item(1) !== first)
            throw Error('stale label order');
        root.textContent = '';
        if (labels.length !== 0) throw Error('detached labels');
        return elapsed;
    })(''' + str(iterations) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms = float(result)
    if not page_ms >= 0:
        raise RuntimeError(f'invalid explicit labels timing: {result}')
    return page_ms, elapsed


def implicit_labels(evaluate, iterations=2048):
    start = time.perf_counter()
    result = evaluate('''(count => {
        const root = document.querySelector('main');
        const first = document.createElement('label');
        const second = document.createElement('label');
        const input = first.appendChild(document.createElement('input'));
        root.innerHTML = '<div>other</div>'.repeat(2048);
        root.append(first, second);
        const labels = input.labels;
        const start = performance.now();
        let matches = 0;
        for (let i = 0; i < count; ++i) {
            if (i % 64 === 0) (i % 128 === 0 ? second : first).appendChild(input);
            if (labels.length === 1 && labels.item(0) === input.parentNode) ++matches;
        }
        const elapsed = performance.now() - start;
        root.appendChild(input);
        if (labels.length !== 0 || labels.item(0) !== null) throw Error('stale implicit label');
        root.textContent = '';
        return JSON.stringify([elapsed, matches]);
    })(''' + str(iterations) + ')')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, matches = json.loads(result)
    if matches != iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid implicit labels batch: {result}')
    return page_ms, elapsed


def label_control(evaluate, iterations=2560):
    result = evaluate('''(() => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('label control requires an empty main');
        for (let i = 0; i < 512; ++i) {
            const node = document.createElement('div');
            node.id = 'unrelated-label-control-' + i;
            root.appendChild(node);
        }
        const labels = ['label-control-a', 'label-control-b'].map(id => {
            const label = document.createElement('label');
            label.htmlFor = id;
            return root.appendChild(label);
        });
        const input = root.appendChild(document.createElement('input'));
        const replacement = root.appendChild(document.createElement('input'));
        input.id = 'label-control-b';
        if (labels[0].control !== null || labels[1].control !== input)
            throw new Error('incorrect initial label control identity');
        window.compareLabelControl = n => {
            let hits = 0, misses = 0, mutations = 0;
            const start = performance.now();
            for (let i = 0; i < n; ++i) {
                const active = Math.floor(i / 128) % 2;
                if (i % 128 === 0) {
                    input.id = active === 0 ? 'label-control-a' : 'label-control-b';
                    ++mutations;
                }
                if (labels[active].control !== input)
                    throw new Error('incorrect label control hit identity at ' + i);
                ++hits;
                if (labels[1 - active].control !== null)
                    throw new Error('incorrect label control miss at ' + i);
                ++misses;
            }
            const elapsed = performance.now() - start;
            input.removeAttribute('id');
            if (labels[0].control !== null || labels[1].control !== null)
                throw new Error('stale label control after ID removal');
            replacement.id = 'label-control-a';
            if (labels[0].control !== replacement || labels[1].control !== null)
                throw new Error('incorrect replacement label control identity');
            replacement.remove();
            if (labels[0].control !== null || labels[1].control !== null)
                throw new Error('stale label control after removal');
            return JSON.stringify([elapsed, hits, misses, mutations, root.children.length]);
        };
        return 'ready';
    })()''')
    if result != 'ready':
        raise RuntimeError(f'label control setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareLabelControl({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, hits, misses, mutations, children = json.loads(result)
    if (hits != iterations or misses != iterations or mutations != (iterations + 127) // 128
            or children != 515 or not page_ms >= 0):
        raise RuntimeError(f'invalid label control batch: {result}')
    return page_ms, elapsed


def file_labels(evaluate, iterations=100, count=100):
    # Connect empty file controls outside both timers; never assign files or value.
    result = evaluate('''(count => {
        const root = document.querySelector('main');
        if (root.children.length !== 0) throw new Error('file labels requires an empty main');
        const inputs = [], lists = [];
        for (let i = 0; i < count; ++i) {
            const input = document.createElement('input');
            input.type = 'file';
            root.appendChild(input);
            const list = input.files;
            if (!input.isConnected || input.multiple !== false || input.hasAttribute('multiple') ||
                input.value !== '' || list.length !== 0)
                throw new Error('incorrect file label setup at ' + i);
            inputs.push(input);
            lists.push(list);
        }
        window.compareFileLabels = n => {
            let toggles = 0, enabled = 0;
            const start = performance.now();
            for (let k = 0; k < n; ++k) {
                // Alternate per pass, not per index: every assignment changes each control.
                const expected = k % 2 === 0;
                for (const input of inputs) {
                    input.multiple = expected;
                    const actual = input.multiple;
                    if (actual !== expected)
                        throw new Error('file multiple did not change at pass ' + k);
                    enabled += Number(actual);
                    ++toggles;
                }
            }
            const elapsed = performance.now() - start;
            let connected = 0, flags = 0, identities = 0;
            for (let i = 0; i < inputs.length; ++i) {
                const input = inputs[i], list = lists[i];
                const expected = n % 2 === 1;
                if (!input.isConnected || input.parentNode !== root || input.type !== 'file')
                    throw new Error('disconnected or incorrect file control at ' + i);
                ++connected;
                if (input.multiple !== expected || input.hasAttribute('multiple') !== expected)
                    throw new Error('incorrect final file multiple flag at ' + i);
                ++flags;
                if (input.files !== list || Object.getPrototypeOf(list) !== FileList.prototype ||
                    list.length !== 0 || list[0] !== undefined || list.item(0) !== null ||
                    input.value !== '')
                    throw new Error('changed FileList identity or nonempty file control at ' + i);
                ++identities;
            }
            return JSON.stringify([elapsed, inputs.length, toggles, enabled, connected,
                                   flags, identities, new Set(lists).size]);
        };
        return 'ready';
    })(''' + str(count) + ')')
    if result != 'ready':
        raise RuntimeError(f'file labels setup failed: {result}')
    start = time.perf_counter()
    result = evaluate(f'window.compareFileLabels({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, inputs, toggles, enabled, connected, flags, identities, unique = json.loads(result)
    if (inputs != count or toggles != count * iterations or enabled != count * ((iterations + 1) // 2)
            or connected != count or flags != count or identities != count or unique != count
            or not page_ms >= 0):
        raise RuntimeError(f'invalid file labels batch: {result}')
    return page_ms, elapsed


def file_lists(evaluate, iterations=2000, *, connect=False):
    script = '''((n, connect) => {
        const inputs = [], lists = [];
        const root = document.querySelector('main');
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const input = document.createElement('input');
            input.type = 'file';
            inputs.push(input);
            lists.push(input.files);
            if (connect) root.appendChild(input);
        }
        const elapsed = performance.now() - start;
        for (let i = 0; i < n; ++i) {
            const input = inputs[i], list = lists[i];
            if (input.isConnected !== connect || input.type !== 'file' || input.files !== list ||
                Object.getPrototypeOf(list) !== FileList.prototype || list.length !== 0 ||
                0 in list || list[0] !== undefined || list[1] !== undefined ||
                list.item(0) !== null || list.item(1) !== null)
                throw new Error('incorrect empty FileList at ' + i);
        }
        window.compareFileLists = {inputs, lists};
        return JSON.stringify([elapsed, new Set(inputs).size, new Set(lists).size]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations}, {json.dumps(connect)})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, inputs, lists = json.loads(result)
    if inputs != iterations or lists != iterations or not page_ms >= 0:
        raise RuntimeError(f'invalid FileList batch: {result}')
    return page_ms, elapsed


def drag_files(evaluate, iterations=256):
    script = '''(n => {
        const dt = new DataTransfer();
        const file = new File(['x'.repeat(131072)], 'payload.txt', {type: 'text/plain'});
        dt.items.add('caption', 'text/plain');
        dt.items.add(file);
        let bytes = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const list = dt.files, current = list[0];
            if (list.length !== 1 || current.name !== 'payload.txt' ||
                current.type !== 'text/plain' || current.size !== 131072)
                throw new Error('incorrect file metadata at ' + i);
            bytes += current.size;
        }
        const elapsed = performance.now() - start;
        window.compareDrag = dt;
        return JSON.stringify([elapsed, bytes, dt.items.length]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, size_sum, items = json.loads(result)
    if size_sum != iterations * 131072 or items != 2 or not page_ms >= 0:
        raise RuntimeError(f'invalid drag files: {result}')
    return page_ms, elapsed


def handlers(evaluate, iterations=5000):
    script = '''(n => {
        const source = 'window.compareHandlerCalls.push([id, event, this]); return id;';
        const buttons = [], seen = new Set();
        const calls = window.compareHandlerCalls = [];
        const event = new Event('click');
        let checksum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const button = document.createElement('button');
            button.id = 'handler-' + i;
            button.setAttribute('onclick', source);
            if (button.parentNode !== null || button.isConnected || calls.length !== 0)
                throw new Error('handler invoked during creation at ' + i);
            buttons.push(button);
        }
        for (let i = 0; i < n; i += 5) {
            const button = buttons[i];
            const handler = button.onclick;
            if (typeof handler !== 'function' || button.onclick !== handler || seen.has(handler) ||
                calls.length !== i / 5)
                throw new Error('incorrect handler identity or unintended invocation at ' + i);
            seen.add(handler);
            const expected = 'handler-' + i;
            if (handler.call(button, event) !== expected || calls.length !== i / 5 + 1)
                throw new Error('incorrect direct handler invocation at ' + i);
            const call = calls[calls.length - 1];
            if (call[0] !== expected || call[1] !== event || call[2] !== button ||
                button.onclick !== handler || calls.length !== i / 5 + 1)
                throw new Error('incorrect handler scope, event, receiver or identity at ' + i);
            checksum += call[0].length;
        }
        const elapsed = performance.now() - start;
        window.compareHandlerButtons = buttons;
        return JSON.stringify([elapsed, buttons.length, seen.size, calls.length, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, count, unique, calls, checksum = json.loads(result)
    expected_calls = len(range(0, iterations, 5))
    expected_checksum = sum(len(f'handler-{i}') for i in range(0, iterations, 5))
    if (count != iterations or unique != expected_calls or calls != expected_calls
            or checksum != expected_checksum or not page_ms >= 0):
        raise RuntimeError(f'invalid handler batch: {result}')
    return page_ms, elapsed


def images(evaluate, iterations=1000):
    script = '''(n => {
        const seen = new Set();
        let calls = 0, checksum = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            const width = i + 1, height = i % 256 + 1;
            const image = new Image(width, height);
            if (seen.has(image) || !(image instanceof Image) ||
                !(image instanceof HTMLImageElement) ||
                Object.getPrototypeOf(image) !== HTMLImageElement.prototype ||
                image.tagName !== 'IMG' || image.parentNode !== null || image.isConnected ||
                image.src !== '' || image.hasAttribute('src') ||
                image.width !== width || image.height !== height ||
                image.getAttribute('width') !== String(width) ||
                image.getAttribute('height') !== String(height))
                throw new Error('incorrect detached Image at ' + i);
            seen.add(image);
            checksum += image.width + image.height;
            ++calls;
        }
        return JSON.stringify([performance.now() - start, calls, seen.size, checksum]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, calls, unique, checksum = json.loads(result)
    expected = iterations * (iterations + 1) // 2 + sum(i % 256 + 1 for i in range(iterations))
    if calls != iterations or unique != iterations or checksum != expected or not page_ms >= 0:
        raise RuntimeError(f'invalid Image batch: {result}')
    return page_ms, elapsed


def srcset(evaluate, warmup=False, densities=512):
    count = 10 if warmup else 200
    # Change one palette entry so warmup doesn't prime the measured GIF's cache.
    gif = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='
    if warmup:
        gif = gif.replace('AAP///', 'AAP//+')
    script = '''((n, gif, densities) => {
        if (window.devicePixelRatio !== 1) throw new Error('srcset requires DPR 1');
        const candidates = [gif + ' 1x'];
        // Chromium may prefer a higher-density data URL even at DPR 1.
        for (let d = 2; d <= densities; ++d) candidates.push('https://img.invalid/' + d + ' ' + d + 'x');
        const prefix = candidates.join(', ') + ', https://img.invalid/duplicate-';
        const sets = Array.from({length: n}, (_, i) => prefix + i + ' 1x');
        const images = window.srcsetImages = [];
        window.srcsetResult = 'pending';
        const start = performance.now();
        for (const set of sets) {
            const image = new Image();
            image.srcset = set;
            images.push(image);
        }
        Promise.all(images.map(image => image.decode())).then(() => {
            const elapsed = performance.now() - start;
            for (const [i, image] of images.entries()) {
                if (!image.complete || image.currentSrc !== gif ||
                    image.naturalWidth !== 1 || image.naturalHeight !== 1)
                    throw new Error('incorrect srcset image at ' + i + ': ' + image.currentSrc);
            }
            window.srcsetResult = JSON.stringify([elapsed, new Set(images).size]);
        }).catch(error => { window.srcsetResult = JSON.stringify(String(error)); });
        return 'started';
    })'''
    start = time.perf_counter()
    if evaluate(f'{script}({count}, "{gif}", {densities})') != 'started':
        raise RuntimeError('srcset batch did not start')
    while time.perf_counter() - start < 10:
        result = evaluate('window.srcsetResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            data = json.loads(result)
            if (not isinstance(data, list) or len(data) != 2 or data[1] != count or not data[0] >= 0
                    or (not warmup and data[0] == 0)):
                raise RuntimeError(f'invalid srcset batch: {result}')
            return data[0], elapsed
        time.sleep(0.005)
    raise TimeoutError(f'srcset decode timed out for {count} images')


def detached_reads(evaluate, iterations=1000):
    script = '''(n => {
        const root = document.querySelector('main');
        const image = document.createElement('img');
        let checked = 0;
        const start = performance.now();
        for (let i = 0; i < n; ++i) {
            root.style.width = (101 + i % 2) + 'px';
            if (image.width !== 0 || image.height !== 0)
                throw new Error('unexpected intrinsic dimensions at ' + i);
            ++checked;
        }
        const elapsed = performance.now() - start;
        return JSON.stringify([elapsed, checked, root.offsetWidth]);
    })'''
    start = time.perf_counter()
    result = evaluate(f'{script}({iterations})')
    elapsed = (time.perf_counter() - start) * 1000
    page_ms, checked, width = json.loads(result)
    if checked != iterations or width != 101 + (iterations - 1) % 2 or not page_ms >= 0:
        raise RuntimeError(f'invalid detached reads: {result}')
    return page_ms, elapsed


@contextmanager
def frame_server(*, policy=False):
    import threading
    from wpt import Handler, WPTServer

    class CountingHandler(Handler):
        def do_GET(self):
            if self.path.startswith('/fonts/Ahem.ttf?64-'):
                self.server.font_requests.append(self.path)
            super().do_GET()

    with WPTServer(('127.0.0.1', 0), CountingHandler) as server:
        server.font_requests = []
        server.generated_headers = {}
        if policy:
            sources = ' '.join(f'https://img{i}.invalid' for i in range(64))
            server.generated_headers['host.html'] = [('Content-Security-Policy', 'img-src ' + sources)]
        server.generated = {
            'host.html': b'<!doctype html><body>',
            'frame.html': b'<!doctype html><script>localStorage.order += location.search</script>',
        }
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/host.html', server.font_requests
        finally:
            server.shutdown()


def frames(evaluate, count=50):
    start = time.perf_counter()
    result = evaluate('''(n => {
        localStorage.order = '';
        window.frameResult = 'pending';
        const frame = document.createElement('iframe');
        let loads = 0;
        frame.onload = () => {
            if (++loads < n) {
                frame.src = '/frame.html?' + loads;
                return;
            }
            const elapsed = performance.now() - start;
            frame.remove();
            window.frameResult = JSON.stringify([elapsed, loads, localStorage.order]);
        };
        const start = performance.now();
        frame.src = '/frame.html?0';
        document.body.appendChild(frame);
        return 'started';
    })(''' + str(count) + ')')
    if result != 'started':
        raise RuntimeError('iframe batch did not start')
    while time.perf_counter() - start < 15:
        result = evaluate('window.frameResult')
        if result != 'pending':
            elapsed = (time.perf_counter() - start) * 1000
            page, loads, order = json.loads(result)
            if loads != count or order != ''.join(f'?{i}' for i in range(count)) or not page > 0:
                raise RuntimeError(f'invalid iframe batch: {result}')
            return page, elapsed
        time.sleep(0.005)
    raise TimeoutError('iframe load sequence did not finish')


def compare(runners, workload, rounds, cached_import_batches=1, font_requests=None):
    samples = {name: [] for name in runners}
    label, measure = {
        'rows': (f'{ROWS} rows', lambda evaluate: batch(evaluate, ROWS)),
        'javascript-feed': ('parse, filter, stable-sort and format 32,768 records', javascript_feed),
        'javascript-feed-phases': ('median of five calls to one feed function on 32,768 records each', javascript_feed_phases),
        'row-phases': (f'{ROWS} rows grouped by operation', row_phases),
        'evaluations': ('Automation diagnostic only (not engine speed): 200 sequential script calls', evaluations),
        'indexed': ('1,500,000 NodeList reads', indexed_reads),
        'list-search': ('50,000 indexOf calls on a static NodeList, shadowing length halfway through', list_search),
        'list-properties': ('50,000 distinct missing NodeList names and 50,000 length reads', list_properties),
        'child-growth': ('4,096 appends with live childNodes tail, midpoint, bounds and length checks', child_growth),
        'token-reads': ('16,384 checked length, item and alternating hit/miss contains calls on a live 256-token class list', token_reads),
        'token-writes': ('96 detached 1,024-token lists, each with a checked 512-argument add and remove', token_writes),
        'token-noops': ('8,192 checked forced-toggle pairs and absent replacements on 256 tokens, with mutation record controls', token_noops),
        'sparse-iterator': ('128 bidirectional SHOW_TEXT scans across 8,192 elements with 32 text nodes, checking 8,192 identities and 256 ends', sparse_iterator),
        'collection-names': ('32,768 namedItem hits and misses on 1,024 live children with 32 ID changes', collection_names),
        **{key: (f'{reads:,} Reflect.ownKeys calls on {n:,} detached HTMLCollection children ({mode})',
                 partial(collection_keys, count=n, mode=mode, reads=reads))
           for key, (n, mode, reads) in COLLECTION_KEYS.items()},
        'collection-ends': ('4,096 indexed identity and length reads on a retained detached class collection, alternating inward: 0, 4095, 1, 4094, ...; bounds, reorder, removal, class and ID mutations checked outside page timing', collection_ends),
        'collection-attributes': ('4,096 data-noise writes on a nonmatching b, each followed by tail identity and length checks on a retained detached class collection of 4,096 matches; bounds, reorder, removal, class and ID mutations checked outside page timing', partial(collection_ends, attributes=True)),
        'selected-index': ('256 alternating tail selections and clears with 16 reads each on 1,024 detached options, plus 4,096 steady reads each at tail, empty and head', selected_index),
        'radio-selection': ('480 selections among 12 required radios beside 128 spans, checking new and prior selection and live validity', radio_selection),
        'meter-updates': ('4096 connected meter writes across three regions with checked value reads', meter_updates),
        'meter-clamped': ('4096 distinct consecutive meter writes above max with checked value reads', partial(meter_updates, clamped=True)),
        'table-edits': ('slide a detached 4,096-row table forward 2,048 entries and back 1,024', table_edits),
        'table-section-rows': ('512 repeated tbody.rows length and tail item checks on 128 detached rows, two cells per row and two spans per cell; mutation controls outside page timing', table_section_rows),
        'table-section-rows-retained': ('512 retained tbody.rows length and tail item checks on 128 detached rows, two cells per row and two spans per cell; mutation controls outside page timing', partial(table_section_rows, retained=True)),
        'cell-index': ('8 forward and reverse cellIndex walks over 1,024 retained alternating th/td cells in a detached row; mutation controls outside page timing', cell_index),
        'option-index': ('8 forward and reverse index walks over 1,024 retained options in a detached select, alternating 16 direct and 16 grouped; controls outside page timing', option_index),
        'collapsed-ranges': ('8,192 collapsed element Range geometry reads among 512 hidden siblings', collapsed_ranges),
        'caret-rects': ('8,192 checked getClientRect reads on four saved CaretPositions, then verify relayout', caret_rects),
        'range-bounds': ('100 shrinking Range bounding boxes across 512 rendered text rows', range_bounds),
        'range-text': ('8,192 whole-node Range bounds on a 4,096-character uppercase line', range_text),
        'range-prefix': ('8,192 Range bounds for the first 32 of 4,096 uppercase characters', partial(range_text, length=32)),
        'range-suffix': ('8,192 Range bounds for the last 32 of 4,096 ASCII characters', partial(range_text, length=32, tail=True)),
        'registry-parse': ('parse 12,288 built-in elements after registering 1,024 custom elements outside timing', registry_parse),
        'registry-names': ('32,768 getName hit/miss pairs; round trip includes 1,024 custom element definitions', registry_names),
        'registry-upgrades': ('register 1,024 definitions with one pending upgrade after 8,192 ordinary elements', registry_upgrades),
        'matrix-dictionary': ('16,384 DOMMatrix.multiplySelf calls with an inherited getter and an own translation', matrix_dictionary),
        'slot-flatten': ('8,192 assignedNodes({flatten:true}) reads of four selected nodes among 512 unrelated host children; every result identity/order checked, nested named/manual fallback and assignment mutations checked outside page timing', slot_flatten),
        'slot-wide': ('4,096 flattened reads of 128 assigned nodes among 512 unrelated children, checking every identity and position', partial(slot_flatten, width=128, reads=4096)),
        'slot-bulk': ('128 flattened reads of 2,048 assigned nodes, checking every identity and position', partial(slot_flatten, width=2048, reads=128)),
        'manual-slots': ('4,096 manual assign calls alternating four Element/Text nodes between two slots among 512 populated unrelated slots; counts, identities and final order checked after page timing', manual_slots),
        'slot-renames': ('8,192 slot name changes with immediate assignedSlot reads across four groups of 16 children', slot_renames),
        'slot-removal': ('128 leaf slot removals with immediate assignedSlot reads among 128 populated unrelated slots; 512 assignments checked before and after timing', slot_removal),
        'slot-append': ('512 precreated light children appended to a connected host with immediate assignedSlot checks; default, named and duplicate slot lists checked outside page timing', slot_append),
        'slot-late': ('512 precreated children appended then named, checking each assignment immediately and both lists and duplicate slot afterwards', partial(slot_append, late=True)),
        'slot-pop': ('512 front, middle and tail light child removals with immediate assignedSlot reads; fallback and reassignment checked outside page timing', slot_pop),
        'shadow-insert': ('256 precreated slot-free node insertions into an internal container of a connected named shadow tree with 512 internal nodes created before 16 slots and 128 light children; assignments, counts, identities and order checked outside page timing', shadow_insert),
        'child-reorder': ('1,024 moves from last to first with penultimate child reads, reverse scan after timing', child_reorder),
        'live-length': ('250,000 live children.length reads with 500 mutations', live_lengths),
        'strings': ('100,000 DOM string reads', string_reads),
        'attribute-names': ('500,000 checked getAttribute calls: lowercase and alternating-case HTML hits, HTML misses, exact and wrong-case SVG names', attribute_names),
        'parsed-attributes': ('8,192 checked reads of distinct 1,024-unit parsed ASCII, Latin-1 and wide attributes', parsed_attributes),
        'string-churn': ('16,384 distinct 1,024-unit Latin-1 attribute writes and checked reads', string_churn),
        'text-joins': ('textContent, wholeText and Range reads across 2,048 split emoji', text_joins),
        'text-normalize': ('normalize 4,096 text nodes containing 2,048 split emoji', partial(text_joins, normalize=True)),
        'normalize-runs': ('normalize 2,048 pairs of text nodes separated by br under a live Range', normalize_runs),
        'normalize-history': ('normalize 2,048 adjacent 64-byte text nodes and retain 2,047 characterDataOldValue records', normalize_history),
        'split-tail': ('256 splitText calls after 16,384 siblings with a live Range at the tail', text_splits),
        'split-interior': ('256 splitText calls with a live Range and one trailing comment', partial(text_splits, interior=True)),
        'text-append': ('8,192 mixed Unicode appends, checking UTF-16 length after each', text_append),
        'text-replace': ('512 checked two-letter edits before 16,384 UTF-16 units with a live Range', text_replace),
        'text-replace-unpaired': ('16,384 checked edits before 4,096 lone surrogates with a live Range', partial(text_replace, unpaired=True)),
        'html-serialization': ('16 innerHTML reads of 256 paragraphs with a changing escaped tail', html_serialization),
        'xml-serialization': ('8 XMLSerializer passes over 4,096 cloned XML children, mutating the root attribute and checking the exact escaped output on every pass', xml_serialization),
        'encoding': ('50,000 TextEncoder.encodeInto calls (offset views, UTF-8 boundaries)', encoding),
        'encoding-prefix': ('140 checked encodeInto calls into 0–5 bytes with a 262,144-unit suffix', encoding_prefix),
        'encoder-stream': ('32 sequential TextEncoderStream writes of 8 KiB ASCII (256 KiB), every byte and close checked', encoder_stream),
        'stream-queue': ('200 default ReadableStreams x 100 integer enqueues, desiredSize and close checked; consumption and checksum after page timing', stream_queue),
        'stream-read': ('20,000 checked integer reads from 200 prefilled default ReadableStreams, through close; enqueue excluded from page timing', partial(stream_queue, time_reads=True)),
        'stream-pipe': ('5,000 ordered integers piped from one prefilled default ReadableStream to a WritableStream, stalling one Promise microtask every 100 chunks; count, close and released locks checked', stream_pipe),
        'stream-write': ('5,000 sequential awaited public writer.write(i) calls and close on one default WritableStream; FIFO, checksum and terminal locks checked; separate rejection-identity control outside both timers', stream_write),
        'header-iteration': ('100 passes over 64 reverse-inserted distinct ASCII Headers names with duplicate values; sorted names and combined values checked on every pass; separate live-mutation control outside both timers', header_iteration),
        'blob-slices': ('128 sequential arrayBuffer reads of distinct 4 KiB slices from one pre-created 8 MiB Blob, alternating direct and nested offsets; every byte and source/result mutation isolation checked outside page timing', blob_slices),
        'blob-stream': ('drain one pre-created 8 MiB Blob through stream().getReader() until done, retaining arbitrary chunks; every byte, repeated EOF and source/result mutation isolation checked outside page timing', blob_stream),
        'blob-text': ('100 sequential awaited text() reads from one pre-created 64 KiB Blob with UTF-8 BOM, non-ASCII scalars and malformed bytes; full output checked on every read', blob_text),
        'cached-imports': ('1000 awaited imports of a loaded nine-module graph; check namespace identity, live exports and single evaluation', cached_imports),
        'module-blockers': ('16,384 inline modules in a retained srcdoc frame; check exact order and counts at DOMContentLoaded and load', module_blockers),
        'shared-imports': ('100 fresh roots re-exporting one loaded graph of 256 leaves; check root IDs, shared object identity, sum and evaluation count', shared_imports),
        'module-fanout': ('100 fresh two-module Blob graphs, 16 concurrent imports each; every tenth graph throws; check namespace/error identity and single evaluation', module_fanout),
        'import-map-resolve': ('10,240 import.meta.resolve calls rotating over 1,024 distinct bare import-map keys; every full URL checked, no fetches', import_map_resolve),
        'module-url-resolve': ('20,000 unique relative import.meta.resolve calls from a long base; every full URL checked, no map or fetches', module_url_resolve),
        'blob-range': ('64 sequential awaited fetch Range and arrayBuffer reads of distinct 4 KiB ranges from one pre-created 8 MiB Blob URL; status, lengths, Content-Range and every byte checked outside page timing; URL revoked in finally', blob_range),
        'clone': ('5,000 structuredClone calls (cyclic graph, Date, Map, offset typed array)', structured_clone),
        'transfer': ('128 structuredClone transfers of one 1 MiB ArrayBuffer through successive graphs', structured_transfer),
        'worker-transfer': ('64 sequential worker round trips of one 1 MiB ArrayBuffer, checking detachment, aliased view and mutations', worker_transfer),
        'idb-cursor': ('256 IndexedDB records with 8 KiB ASCII payloads, ascending keys then descending values; order, identity, payloads and null completion checked', indexed_db),
        'idb-put': ('128 success-chained out-of-line key puts of objects with aliased 64 KiB Uint8Arrays in one transaction through completion; every stored byte and alias checked outside both timers, then delete database', partial(indexed_db, count=128, mode='put')),
        'idb-compound': ('4,096 queued puts with inline id and numeric [tag, id] index through transaction completion; every returned key checked, index order and stored values verified outside both timers', partial(indexed_db, count=4096, mode='compound')),
        'idb-keys': ('64 sequential getAllKeys calls over 128 preseeded records with 64 KiB value payloads in one readonly transaction through completion; every key checked on every call, setup and deletion outside both timers', partial(indexed_db, count=128, mode='keys')),
        'idb-values': ('32 sequential getAll calls over 128 small nested objects in one readonly transaction through completion; every field, alias and clone identity checked on every call, setup and deletion outside both timers', partial(indexed_db, count=128, mode='values')),
        'idb-names': ('4,096 objectStoreNames reads over 64 stores, checking length and one rotating name per read; UTF-16 order and create, rename and delete snapshots checked outside both timers', partial(indexed_db, count=4096, mode='names')),
        'idb-index-names': ('4,096 indexNames reads on one store with 64 indexes, checking length and one rotating name per read; UTF-16 order and create, rename and delete snapshots checked outside both timers', partial(indexed_db, count=4096, mode='index-names')),
        'idb-metadata': ('256 serial readonly transactions through completion, checking store identity and two index definitions on every transaction', partial(indexed_db, mode='metadata')),
        'idb-writers': ('512 empty readwrite transactions queued together on one store, checking every completion in creation order', partial(indexed_db, count=512, mode='writers')),
        'idb-index': ('512 sequential IDBIndex.getKey calls in one readonly transaction through completion; three passes over 128 tags with four records each, then 128 misses; lowest primary key or undefined checked on every call', partial(indexed_db, count=512, mode='index')),
        'response': ('2,000 empty Response constructions and status/body reads', empty_responses),
        'response-read': ('Response.arrayBuffer() consumes 1,024 offset Uint8Array chunks of 8 KiB (8 MiB), every byte checked after page timing', response_read),
        'urls': ('2,000 URL constructions and href/pathname/search/hash reads (no searchParams)', urls),
        'hyperlinks': ('8,192 anchor/area href, pathname, search and hash checks with 32 base writes', hyperlinks),
        'reflected-urls': ('8,192 checked URL reads each on q, blockquote, link and input across base and attribute writes', reflected_urls),
        'query-appends': ('2,048 URL-backed searchParams appends through the final href read; full query checked outside page timing', query_appends),
        'query-sorts': ('500 repeated sorts and pathname reads on 256 ordered URL query pairs', query_sorts),
        'query-resorts': ('500 sorts and pathname reads on 256 URL query pairs after 400 delete/append edits', partial(query_sorts, mutate=True)),
        'window-names': ('10,000 live window[name] reads over 100 unique div IDs', window_names),
        'fragment-ids': ('10,000 detached DocumentFragment.getElementById reads over 1,000 unique div IDs', fragment_ids),
        'closest-class': ('32,768 checked closest calls on shallow and deep nodes, swapping class hits and misses', closest),
        'closest-id': ('32,768 checked closest calls on shallow and deep nodes, swapping ID hits and misses', partial(closest, by_id=True)),
        'selectors': ('16,000 querySelector/matches/closest calls alternating four complex selectors on six detached elements', selectors),
        'live-tags': ('20,000 alternating getElementsByTagName calls on one detached root with live mutation checks', live_tags),
        'observer': ('10,000 unrelated text data changes at depth 100 with a live detached MutationObserver', observer),
        'observer-filter': ('2,000 text writes at depth 128 under an attributes-only subtree observer; characterData controls outside both timers', observer_filter),
        'observer-disconnect': ('disconnect one observer from 8,192 nodes; host includes setup, mutation checks and re-registration', observer_disconnect),
        'text-lengths': ('60,000 checked UTF-16 lengths across 600 replacements and 600 appends', text_lengths),
        'text-tail': ('200 insertion and deletion pairs before the last character of 65,538 UTF-16 units with a live Range', text_tail),
        'text-siblings': ('32,768 checked textContent reads across 32 detached elements with 128 Text children each', text_siblings),
        'wide-getters': ('1,024 checked Text.data reads alternating two 65,536-unit strings with lone surrogates', wide_getters),
        'wide-setters': ('4,096 Text.data writes alternating a BMP character and a lone surrogate after 16,383 ASCII units', wide_setters),
        'text-arguments': ('16,384 unique 1,024-unit ASCII, Latin-1 and wide data writes with numeric length checks on one detached Text node', text_arguments),
        'nullable-arguments': ('16,384 unique 1,024-unit textContent writes with checked lengths on one detached Text node', partial(text_arguments, mode='textContent')),
        'replace-arguments': ('16,384 unique 1,024-unit replaceData calls with checked lengths on one detached Text node', partial(text_arguments, mode='replaceData')),
        'enum-arguments': ('100,000 distinct invalid 256-byte ASCII responseType writes and checked reads', enum_arguments),
        'enum-repeated': ('100,000 invalid responseType writes of one 256-byte ASCII value and checked reads', partial(enum_arguments, repeated=True)),
        'text-writes': ('15,000 data writes on distinct preallocated detached text nodes without ranges', text_writes),
        'css-adoption': ('200 adoptedStyleSheets push/pop pairs over 64 retained sheets, identities and cascade checked after page timing', css_adoption),
        'empty-style': ('50,000 empty textContent and innerHTML writes on a connected empty style element', empty_style),
        'rule-presence': ('32,768 in-operator checks on a retained CSSRuleList', rule_presence),
        'css-rule-scan': ('50 passes over 256 retained CSS rules, checking each selector and color', css_rule_scan),
        'font-check': ('8,192 FontFaceSet.check hit/miss pairs across 512 unloaded families', font_check),
        'font-rules': ('256 font rule insert/delete pairs with synchronous size checks beside 8,192 unchanged rules', font_rules),
        'font-demand': ('64 CSS font URLs, only the last family used for four glyphs', font_demand),
        'font-repeat': ('8,192 Unicode hit/miss pairs on one shorthand among 512 families', partial(font_check, repeated=True)),
        'font-subsets': ('4,096 Unicode hit/miss pairs on one family with 512 subsets', partial(font_check, subsets='sparse')),
        'font-overlap': ('4,096 hit/miss pairs with 512 faces covering the same character', partial(font_check, subsets='overlap')),
        'inline-css-text': ('4,096 checked inline cssText reads with 128 declarations and 64 mutations', inline_css_text),
        'style-fragments': ('512 edits to the last of 258 text nodes with live padding checks', style_fragments),
        'keyframe-writes': ('256 equivalent keyframe edits with live animation reads, then change and restore', keyframe_writes),
        'computed-names': ('50 computed style enumerations with 512 custom properties, all names checked after timing', computed_names),
        'slotted-style': ('4,096 checked item(0) reads on a retained computed style 128 levels below a slotted child', slotted_style),
        'css-style-churn': ('1,600 unique 65-rule style blocks, checking computed margins after each insertion and removal', css_style_churn),
        'collections': ('20,000 distinct NodeLists with alternating selectors and indexed reads', collections),
        'events': ('20,000 Event constructions, own isTrusted descriptors and value checks', events),
        'listeners': ('20,000 dispatches of one Event on one EventTarget, 40,000 listener calls', listeners),
        'input-events': ('10,000 mousemove dispatches across 100 connected patterned text inputs in a form', input_events),
        'touch-lists': ('5,000 retained TouchEvents, lists checked after page timing', partial(create_events, interface='TouchEvent')),
        'drag-events': ('5,000 retained DragEvents, defaults checked after page timing', partial(create_events, interface='DragEvent')),
        'file-lists': ('2,000 detached file inputs and first files reads, empty FileLists checked after page timing', file_lists),
        'file-controls': ('2,000 file inputs appended after reading files, identity checked after page timing', partial(file_lists, connect=True)),
        'form-values': ('200,000 value assignments on 200 connected text/password inputs (90% same, 10% changed), checks after page timing', form_values),
        'editing-spaces': ('64 space/letter insertions after a 4,096-character prefix and emoji', editing_spaces),
        'unlink-selection': ('16 checked single-link selections before 2,048 unrelated spans and an untouched link', unlink_selection),
        'editing-deletes': ('64 backward deletions after 8,192 accented letters with final layout', editing_deletes),
        'selection-font': ('64 alternating checked font queries after 1,024 unrelated spans', selection_font),
        'article-edits': ('384 highlights in 96 editable paragraphs', article_edits),
        'range-clone': ('clone two middle children among 2,048 detached siblings; compare µs/call', range_clone),
        'range-clone-rss': ('retain 8,192 two-child fragments through the RSS sample', range_clone_rss),
        'range-delete': ('16 checked two-node deletions near the start of 2,048 siblings', range_delete),
        'range-delete-middle': ('320 two-node deletions at offset 256 in each of 32 fragments of 1,024 siblings', range_delete_middle),
        'range-tail': ('4,096 last-child removals with a live Range endpoint check each time', range_tail),
        'range-strings': ('checked Range.toString() calls in 4,096 detached spans', range_strings),
        'node-contains': ('six batches of 10,000 Node.contains queries at depth 512', node_queries),
        'node-equality': ('Node.isEqualNode on self, equal copies and first or last differing text', node_queries),
        'range-order': ('512 checked boundary comparisons walking backward among 4,096 sibling text nodes', range_order),
        'editable-reads': ('16,384 checked isContentEditable reads at depth 64 with 16 ancestor writes', editable_reads),
        'block-depth': ('128 checked width changes through 48 levels with two children each', block_layout),
        'block-width': ('128 checked width changes over eight branches of 12 levels each', partial(block_layout, wide=True)),
        'wide-blocks': ('32 checked width changes over 4,096 flat siblings with positioned descendants', wide_blocks),
        'form-validity': ('2,048 distinct nonempty required text value edits among 256 connected text inputs in one fieldset, checking value and form/fieldset/input :valid each time', form_validity),
        'form-checks': ('256 valid and 256 invalid checkValidity calls on 128 required inputs under 12 ancestors, with 512 checked invalid events', form_checks),
        'textarea-values': ('200 equal 64 KiB LF multiline value writes on one detached textarea', textarea_values),
        'textarea-entities': ('16 parses of one textarea with 2,048 entities', parse_entities),
        'textarea-siblings': ('16 parses of 2,048 entities split across 16 textareas', partial(parse_entities, siblings=16)),
        'div-entities': ('128 parses of one div with 2,048 entities', partial(parse_entities, tag='div')),
        'fractional': ('250,000 distinct fractional DOMRect.x writes and reads', fractional),
        'rotating-rects': ('250,000 distinct fractional DOMRect.x writes and reads across 8 rectangles',
                           partial(fractional, rotating=True)),
        'pattern-values': ('20,000 changing value assignments and patternMismatch reads on one connected text input', pattern_values),
        'form-names': ('8,192 repeated singleton, missing and duplicate form[name] reads each among 256 unrelated controls, checking element identity and duplicate contents without list identity; mutation controls outside page timing', form_names),
        'named-controls': ('three live validation passes over 500 named checkboxes among 5,000 siblings', named_controls),
        'document-title': ('512 reads each with missing, late and early titles among 4,096 siblings', document_title),
        'document-names': ('eight document own-key enumerations across 1,024 named forms', document_names),
        'implicit-labels': ('2,048 live labels length/item pairs and 32 moves among 2,048 unrelated siblings', implicit_labels),
        'explicit-labels': ('2,048 live labels length/item pairs and 32 ID changes among 2,048 unrelated siblings', explicit_labels),
        'label-control': ('2,560 label.control hit/miss pairs among 512 unrelated nodes, 20 ID mutations; every hit identity and null miss checked, replacement and removal controls outside page timing', label_control),
        'file-labels': ('10,000 changing multiple assignments on 100 connected empty file inputs, per-toggle readback and final identity checks', file_labels),
        'drag-files': ('256 DataTransfer.files metadata reads for a 128 KiB file', drag_files),
        'handlers': ('5,000 detached buttons with onclick attributes, 1,000 direct handler calls', handlers),
        'frames': ('50 sequential same-origin iframe loads', frames),
        'layout-reads': ('4,096 checked style, offset and bounding box reads across 32 parent resizes', layout_reads),
        'offset-sizes': ('4,096 checked offset size pairs under 96 static ancestors and 32 resizes', offset_sizes),
        'inline-offsets': ('1,024 checked position triples inside a 256-line inline', inline_offsets),
        'rect-lists': ('four alternating Element and Range geometry lists of 4,096 lines, verifying snapshot and hidden states outside timing', rect_lists),
        'rect-all': ('four alternating Element and Range geometry lists, reading all 4,096 rectangles per list', partial(rect_lists, full=True)),
        'inline-wrap': ('four forced layouts of 4,096 sibling spans inside one inline, alternating one and eight words per line', inline_wrap),
        'text-repeat': ('15 identical writes to 1,024 lines of connected text, checking width and height after each', text_layout),
        'text-reflow': ('15 equal-length last-line changes in 1,024 lines, checking alternating widths and constant height', partial(text_layout, change=True)),
        'row-reflow': ('15 equal-length changes each to the first and last of 4,096 blocks, checking height and sibling placement', row_reflow),
        'scroll-reads': ('8,192 checked reads of the last of 2,048 scroll boxes, then verify movement and insertion', scroll_reads),
        'scroll-writes': ('1,024 checked moves of the last of 2,048 scroll boxes', lambda evaluate, warmup=False: scroll_reads(evaluate, warmup, move=True)),
        'scroll-pairs': ('1,024 checked pairs of alternating scroll writes', scroll_pairs),
        'dirty-deep': ('64 layout flushes after edits at depths 128 and 135', dirty_branches),
        'dirty-shallow': ('64 layout flushes after edits at depths 2 and 9', partial(dirty_branches, depth=2)),
        'id-queries': ('512 ID hit/miss pairs beside changing duplicate IDs after 3,000 rows', id_queries),
        'scoped-ids': ('512 element ID hit/miss pairs beside changing duplicate IDs after 3,000 rows', partial(id_queries, scoped=True)),
        'duplicate-ids': ('512 scoped duplicate ID hit/miss pairs beside unrelated ID changes after 3,000 rows', partial(id_queries, scoped=True, duplicate=True)),
        'scoped-controls': ('2,048 four-control queries beside changing duplicate IDs after 8,192 spans', scoped_controls),
        'scoped-controls-clean': ('2,048 four-control queries with unchanged IDs after 8,192 spans', partial(scoped_controls, clean=True)),
        'direct-deep': ('256 class/tag query pairs over 34 children and 4,098 descendants', direct_children),
        'direct-wide': ('256 class/tag query pairs over 4,098 direct children', partial(direct_children, wide=True)),
        'connect-subtree': ('attach one prepared subtree with 16,384 leaves, checking count and connectivity', connect_subtree),
        'connect-replace': ('install 16,384 prepared leaves in an empty body with replaceChildren, checking count and connectivity', partial(connect_subtree, replace=True)),
        'connect-policy': ('attach 16,384 leaves under a verified 64-source image policy', partial(connect_subtree, policy=True)),
        'order-cluster': ('65,536 sibling comparisons at gaps 2–9', partial(document_order, case='cluster')),
        'order-distant': ('65,536 sibling comparisons at gaps 1536–1543', partial(document_order, case='distant')),
        'order-edges': ('16,384 alternating second and penultimate removals with live Range checks', partial(document_order, case='edges')),
        'sibling-order': ('4,096 checked adjacent and nonadjacent sibling comparisons at path length 128', sibling_order),
        'receiver-pairs': ('250,000 checked nodeType reads alternating Text and Comment', receiver_pairs),
        'receiver-pool': ('262,144 checked firstChild identity reads across 8,192 retained parents', receiver_pool),
        'child-counts': ('1,024 checked element counts across alternating element and comment mutations on 4,096 children', child_counts),
        'named-spans': ('32,768 retained named spans without animations in a detached tree', named_spans),
        'animation-replacement': ('time to next frame after finishing 4,096 effects, every 16th persisted', animation_replacement),
        'animation-samples': ('512 checked opacity samples across 513 keyframes in shuffled order', animation_samples),
        'animation-sparse': ('512 checked seeks across 8,193 opacity frames and two endpoint-only margins', partial(animation_samples, sparse=True)),
        'animation-steps': ('2,048 checked seeks and opacity reads across 64 easing steps', animation_steps),
        'animation-seeks': ('4 seeks each on 2,048 targetless animations with time and state checks', animation_seeks),
        'animation-cancels': ('2,048 listener-free animation cancellations with idle state checks', animation_cancels),
        'scroll-offsets': ('1,024 instant element scrolls checking both coordinates after each move', scroll_offsets),
        'frame-size': ('8,192 checked iframe viewport size reads with 16 alternating widths', frame_size),
        'frame-count': ('100,000 window.length reads with 16 child frames', frame_count),
        'images': ('1,000 detached Image constructions and dimension checks (no src)', images),
        'srcset': ('200 detached images with 512 srcset densities plus duplicate 1x, DPR 1', srcset),
        'srcset-short': ('200 detached images with 3 srcset densities plus duplicate 1x, DPR 1',
                         lambda evaluate, warmup=False: srcset(evaluate, warmup, 3)),
        'detached': ('1,000 unrelated style changes and detached image size reads', detached_reads),
    }[workload]
    warmup = {'encoding': '500 encodeInto calls', 'clone': '100 structuredClone calls',
              'javascript-feed': '2,048 warmup records',
              'javascript-feed-phases': 'one checked full-size warmup call',
              'encoding-prefix': 'same cases with a 32-unit suffix, one untimed pass before each batch',
              'evaluations': '20 sequential calls',
              'sparse-iterator': 'four checked cycles on a separate tree',
              'token-reads': '256 checked iterations on a separate element',
              'token-writes': 'four checked add/remove pairs on separate elements',
              'token-noops': '256 checked iterations on a separate element',
              **dict.fromkeys(COLLECTION_KEYS, 'two checked warmup calls on a separate collection of the same size'),
              'collection-ends': '32 checked inward reads and length checks on a separate detached fixture, with full bounds and mutation controls',
              'collection-attributes': '32 warmup writes with tail and length checks on a separate detached fixture, with full bounds and mutation controls',
              'selected-index': '8 changes and steady reads on a separate 32-option select',
              'radio-selection': '24 warmup selections in a separate group',
              'meter-updates': '256 warmup writes on a separate meter',
              'meter-clamped': '256 warmup writes on a separate meter',
              'table-edits': '32 forward and 16 backward updates on a separate 64-row table',
              'table-section-rows': '128 checked iterations on a separate 32-row fixture, with full mutation controls',
              'table-section-rows-retained': '128 checked iterations on a separate 32-row fixture, with full mutation controls',
              'cell-index': '2 forward and reverse walks on a separate 64-cell row, with full mutation controls',
              'option-index': '2 forward and reverse walks on a separate 64-option select, with full mutation controls',
              'caret-rects': '64 warmup reads on a separate fixture',
              'matrix-dictionary': '128 checked translations on a separate matrix',
              'slot-flatten': '64 checked reads plus full mutation controls on separate fixtures, removed',
              'slot-wide': '64 checked reads plus full mutation controls on separate fixtures, removed',
              'slot-bulk': '16 checked reads plus full mutation controls on separate fixtures, removed',
              'manual-slots': '32 assign calls on a separate fixture with 512 unrelated slots, fully checked and removed',
              'slot-removal': '8 removals on a separate fixture with 128 unrelated slots, fully checked and removed',
              'slot-append': '32 appends on a separate fixture, fully checked and removed',
              'slot-late': '32 appends and name changes on a separate fixture, fully checked and removed',
              'slot-pop': '32 light child removals on a separate fixture, fully checked and removed',
              'shadow-insert': '8 insertions on a separate full-size fixture, fully checked and removed',
              'encoder-stream': '2 writes on a separate stream, fully consumed and closed',
              'stream-queue': '10 separate streams x 100 enqueues, fully consumed and closed',
              'stream-read': '10 separate streams x 100 reads, fully consumed and closed',
              'stream-pipe': '100 chunks on a separate pipe, fully consumed and closed',
              'stream-write': '100 writes on a separate sink, fully closed and checked',
              'header-iteration': '10 checked passes over a separate header list',
              'blob-slices': '8 reads from a separate 8 MiB Blob, fully checked and released',
              'blob-stream': 'one separate 64 KiB Blob stream, fully drained, checked and released',
              'blob-text': '8 reads from a separate 64 KiB Blob, fully checked and released',
              'cached-imports': '20 imports of a separate nine-module graph',
              'module-blockers': '64 inline modules in a separate frame removed before measurement',
              'shared-imports': '10 roots sharing a separate 256-leaf graph',
              'module-fanout': '10 separate graphs with 16 callers each, including one throwing graph',
              'import-map-resolve': '320 checked resolutions over 32 disjoint warmup keys in the same map; map/module setup outside both timers',
              'module-url-resolve': '320 disjoint relative URLs; module, inputs and expected URLs prepared outside both timers and released before RSS snapshots',
              'blob-range': '4 reads from a separate 8 MiB Blob URL, fully checked and revoked',
              'transfer': '8 transfers on a separate buffer, then release warmup graph',
              'worker-transfer': '4 round trips on a separate worker and buffer, then terminate and revoke',
              'idb-cursor': 'both walks over a separate 16-record database, then delete it',
              'idb-put': '8 puts in a separate database, fully verified and deleted',
              'idb-compound': '32 puts in a separate database, fully verified and deleted',
              'idb-keys': '64 checked calls over a separate 16-record database, then delete it',
              'idb-values': '32 checked calls over a separate 16-record database, then delete it',
              'idb-names': '256 checked reads over a separate 64-store database, then delete it',
              'idb-index-names': '256 checked reads over a separate database with 64 indexes on one store, then delete it',
              'idb-metadata': '16 checked transactions on a separate database, then delete it',
              'idb-writers': '32 ordered writers on a separate database, then delete it',
              'idb-index': '32 checked calls over a separate 32-record database, then delete it',
              'response': '100 empty responses', 'urls': '100 URLs', 'images': '50 detached images',
              'hyperlinks': '512 alternating anchor and area checks with two base writes',
              'reflected-urls': '512 checked reads per property on separate inert documents',
              'query-appends': '128 checked appends on a separate URL',
              'query-sorts': '50 repeated sorts on a separate URL',
              'query-resorts': '50 sorts with 40 edits on a separate URL',
              'text-joins': 'three checked reads across 64 split emoji',
              'text-normalize': 'normalize a separate fragment of 64 split emoji',
              'normalize-runs': 'normalize a separate fragment of 64 pairs with checked endpoints',
              'normalize-history': 'normalize 32 text nodes, check the old values and release the records',
              'split-tail': '16 splits at the end of a separate fragment after 32 siblings',
              'split-interior': '16 splits before a comment in a separate fragment after 32 siblings',
              'text-append': '64 checked appends to a separate text node',
              'text-replace': '32 checked replacements on a separate text node',
              'text-replace-unpaired': '32 checked replacements on a separate text node',
              'html-serialization': '2 checked reads of a separate eight-paragraph fragment',
              'xml-serialization': '2 fully checked passes over a separate 128-child XML document',
              'response-read': '8 chunks on a separate stream, fully consumed and checked',
              'window-names': '500 named reads, then remove warmup DOM and closure',
              'fragment-ids': '100 ID reads, then release warmup fragment closure',
              'closest-class': '512 warmup calls on a separate detached chain',
              'closest-id': '512 warmup calls on a separate detached chain',
              'selectors': '200 selector calls, then release warmup detached DOM closure',
              'live-tags': '80 tag calls, then release warmup detached DOM closure',
              'observer': '100 changes, then disconnect and release warmup observer and trees',
              'observer-filter': '100 filtered writes and both delivery controls on a separate detached tree',
              'observer-disconnect': 'disconnect from 64 separate nodes',
              'text-lengths': '300 checked length reads on the same detached text node',
              'text-siblings': '1,024 checked textContent reads on the same detached elements',
              'wide-getters': '64 checked reads on the same two nodes',
              'wide-setters': '256 writes on the same detached node with sampled readback',
              'text-arguments': '1,024 writes with separate values after preallocating all inputs',
              'nullable-arguments': 'null, undefined, nested conversion and 1,024 writes with separate preallocated inputs',
              'replace-arguments': 'nested index conversion and 1,024 replacements with separate preallocated inputs',
              'enum-arguments': '1,000 disjoint writes after preallocating all inputs',
              'enum-repeated': '1,000 disjoint writes after preallocating all inputs',
              'text-writes': '100 text writes, then release warmup detached nodes and closure',
              'css-adoption': '10 warmup pairs on the same sheets',
              'empty-style': '100 warmup writes and a real insertion and removal',
              'rule-presence': '64 checks after parsing, plus one rule read',
              'css-rule-scan': '2 passes over the same rules',
              'font-check': '512 hit/miss pairs on a separate set of faces, then clear',
              'font-rules': 'parse the background stylesheet and check eight edit pairs',
              'font-demand': 'two distinct warmup URLs with one family used',
              'font-repeat': '512 Unicode hit/miss pairs on a separate set of faces, then clear',
              'font-subsets': '512 Unicode hit/miss pairs on a separate set of faces, then clear',
              'font-overlap': '512 overlapping hit/miss pairs on a separate set of faces, then clear',
              'inline-css-text': '128 checked reads on a separate detached element',
              'style-fragments': '16 edits on the same stylesheet',
              'keyframe-writes': '16 equivalent writes on a separate paused animation',
              'computed-names': '2 enumerations on the same element',
              'slotted-style': '64 reads on the same leaf',
              'css-style-churn': '20 distinct warmup blocks',
              'string-churn': '128 disjoint attribute values',
              'attribute-names': 'prepare detached HTML and SVG elements and run 5,000 checked lookups',
              'parsed-attributes': 'parse 8,320 elements and read the first 128 attributes',
              'events': '50 Events',
              'listeners': '100 dispatches, then release warmup target, event and listeners',
              'input-events': '500 dispatches, then remove warmup form and release event and listeners',
              'touch-lists': '50 TouchEvents, then release warmup events',
              'drag-events': '50 DragEvents, then release warmup events',
              'file-lists': '50 file inputs, then release warmup inputs and lists',
              'file-controls': '50 connected file inputs, then clear the container and references',
              'form-values': '400 value writes, then clear warmup controls and closure',
              'editing-spaces': '64 pairs with a 320-character prefix and emoji',
              'unlink-selection': '16 selections before 320 unrelated spans in a separate host',
              'editing-deletes': '64 deletions after 320 accented letters in a separate host',
              'selection-font': '64 queries after 320 unrelated spans in a separate host',
              'article-edits': '32 highlights in a separate eight-paragraph article',
              'range-clone': 'two clones and boundary checks on a separate 2,048-child tree',
              'range-clone-rss': 'check and drop two clones on the same 2,048-child tree',
              'range-delete': '16 deletions on a separate 320-node fragment',
              'range-delete-middle': '320 deletions on a separate 1,024-node fragment',
              'range-tail': '320 checked removals from a separate fragment',
              'range-strings': '22 boundary checks and ten warmup calls before each adaptive batch',
              'node-contains': '2,000 checked calls per case on the same trees',
              'node-equality': '256 checked calls per case on the same detached trees',
              'range-order': '512 comparisons on a separate 320-node fragment',
              'editable-reads': '2,048 checked reads with both inherited and blocked editing, then reparent',
              'block-depth': 'eight checked resizes on a separate narrow tree',
              'block-width': 'eight checked resizes on a separate wide tree',
              'wide-blocks': 'eight checked resizes on a separate 4,096-row list',
              'form-validity': '64 checked edits on a separate 16-input form, with full invalidation/restoration controls, then remove',
              'form-checks': 'eight valid and eight invalid calls on a separate form, then disable, repair and remove',
              'textarea-values': '10 equal writes, then release warmup textarea and closure',
              'textarea-entities': 'one warmup textarea with 32 entities',
              'textarea-siblings': 'one warmup parse of 32 entities across 16 textareas',
              'div-entities': 'one warmup div with 32 entities',
              'fractional': '5,000 disjoint warmup values, then release warmup rectangle and closure',
              'rotating-rects': '5,000 disjoint warmup values, then release warmup rectangles and closure',
              'pattern-values': '100 writes, then remove warmup input and closure',
              'form-names': '128 checked read triples and full mutation controls on a separate form, then remove',
              'named-controls': 'three passes over 10 checkboxes among 100 siblings, then clear',
              'document-title': '32 reads per position on a separate fixture, then clear',
              'document-names': 'eight reads on 64 forms, then one untimed read on the full fixture',
              'implicit-labels': '128 reads and two moves on a separate fixture, then clear',
              'explicit-labels': '128 reads and two ID changes on a separate fixture, then clear',
              'label-control': '256 checked hit/miss pairs and mutation controls on a separate fixture, then clear',
              'file-labels': '400 toggles, then clear warmup controls and closure',
              'drag-files': '8 reads on a separate drag data store',
              'handlers': '50 detached buttons and 10 direct handler calls',
              'frames': '3 iframe loads',
              'layout-reads': '64 checked triples in a separate subtree',
              'offset-sizes': '64 size pairs in a separate subtree',
              'inline-offsets': '32 position triples in a separate subtree',
              'rect-lists': 'four lists of 64 lines in a separate subtree',
              'rect-all': 'four fully checked lists of 64 lines in a separate subtree',
              'inline-wrap': 'four layouts of 64 words in a separate subtree',
              'text-repeat': '15 identical writes on a separate 32-line text node',
              'text-reflow': '15 last-line changes on a separate 32-line text node',
              'row-reflow': '30 changes in a separate tree of 64 blocks',
              'scroll-reads': '64 reads in a separate tree',
              'scroll-writes': '64 moves in a separate tree',
              'scroll-pairs': '64 pairs in a separate tree',
              'dirty-deep': 'four checked flushes on separate branches',
              'dirty-shallow': 'four checked flushes on separate branches',
              'id-queries': '16 pairs on a separate tree',
              'scoped-ids': '16 pairs on a separate tree',
              'duplicate-ids': '16 pairs on a separate tree',
              'scoped-controls': '32 reads on a separate form',
              'scoped-controls-clean': '32 reads on a separate form',
              'direct-deep': '16 pairs on a separate deep tree',
              'direct-wide': '16 pairs on a separate wide tree',
              'connect-subtree': '128 leaves in a separate tree, then removed',
              'connect-replace': '128 leaves in a separate tree, then removed',
              'connect-policy': '128 leaves in a separate tree, then removed',
              'order-cluster': '128 warmup comparisons', 'order-distant': '128 warmup comparisons',
              'order-edges': '128 warmup removals',
              'sibling-order': '16 pairs on a separate tree',
              'receiver-pairs': '10,000 reads on a separate pair',
              'receiver-pool': '1,024 reads on 256 separate parents',
              'child-counts': '16 reads in a separate fragment',
              'named-spans': '128 spans in a separate tree',
              'animation-replacement': '64 effects on another target',
              'animation-samples': '16 samples on another target',
              'animation-sparse': '16 samples on another target',
              'animation-steps': '32 seeks on a separate target',
              'animation-seeks': '32 separate animations',
              'animation-cancels': '32 separate cancellations',
              'scroll-offsets': '64 checked scrolls in a separate box',
              'frame-size': '1,024 checked dimension pairs in the same iframe',
              'frame-count': '16 blank frames and 1,000 warmup reads',
              'srcset': '10 warmup images', 'srcset-short': '10 warmup images',
              'collections': '50 NodeLists', 'detached': '50 style changes and size reads'}.get(
        workload, '500 warmup rows')
    if workload == 'cached-imports' and cached_import_batches > 1:
        label = f'{cached_import_batches} batches in one session, each: {label}'
    print(f'{label}, {warmup}')
    page_label, host_label = 'page', 'round trip'
    if workload == 'evaluations':
        page_label, host_label = 'page clock including automation', 'host round trips'
    elif workload == 'encoding-prefix':
        page_label, host_label = 'page calls and checks (zero = below clock resolution)', 'host including setup and preflight'
    elif workload in ('enum-arguments', 'enum-repeated'):
        page_label, host_label = 'page invalid writes and checks', 'host including valid controls, excluding setup'
    elif workload == 'row-reflow':
        page_label, host_label = 'page edits and height checks', 'host including construction, layout and cleanup'
    elif workload == 'receiver-pool':
        page_label, host_label = 'page identity reads and checks', 'host including setup and reparenting'
    elif workload == 'token-writes':
        page_label, host_label = 'page token writes and order checks', 'host including setup and mutation controls'
    elif workload == 'token-noops':
        page_label, host_label = 'page token no-ops and checks', 'host including setup and mutation controls'
    elif workload == 'token-reads':
        page_label, host_label = 'page token reads and checks', 'host including setup and mutation controls'
    elif workload == 'sparse-iterator':
        page_label, host_label = 'page traversal and checks', 'host including tree construction'
    elif workload in COLLECTION_KEYS:
        page_label, host_label = 'page ownKeys and counts', 'host including setup and key transfer'
    elif workload == 'collection-ends':
        page_label, host_label = 'page inward reads and length checks (zero = below clock resolution)', 'host including setup and mutation controls'
    elif workload == 'collection-attributes':
        page_label, host_label = 'page data-noise writes and tail and length checks (zero = below clock resolution)', 'host including setup and mutation controls'
    elif workload == 'selected-index':
        page_label, host_label = 'page phase sum (zero = below clock resolution)', 'host including setup and order checks'
    elif workload == 'radio-selection':
        page_label, host_label = 'page selections and checks', 'host including setup, deselection and removal'
    elif workload in ('meter-updates', 'meter-clamped'):
        page_label, host_label = 'page writes and checks', 'host including setup, max expansion and removal'
    elif workload == 'table-edits':
        page_label, host_label = 'page row edits and cell writes', 'host including setup and both order checks'
    elif workload in ('table-section-rows', 'table-section-rows-retained'):
        page_label, host_label = 'page rows reads and checks (zero = below clock resolution)', 'host including setup and mutation controls'
    elif workload == 'cell-index':
        page_label, host_label = 'page cellIndex reads and checks (zero = below clock resolution)', 'host including setup and mutation controls'
    elif workload == 'option-index':
        page_label, host_label = 'page option index reads and checks (zero = below clock resolution)', 'host including setup and mutation controls'
    elif workload in ('slot-flatten', 'slot-wide', 'slot-bulk'):
        page_label, host_label = 'page flattened reads and checks', 'host including setup, mutation controls and cleanup'
    elif workload == 'manual-slots':
        page_label, host_label = 'page synchronous assign calls', 'host including setup, checks and removal'
    elif workload in ('slot-removal', 'slot-pop'):
        page_label, host_label = 'removals and reads (zero = below clock resolution)', 'host including setup, checks and cleanup'
    elif workload in ('slot-append', 'slot-late'):
        page_label, host_label = 'appends and reads (zero = below clock resolution)', 'host including setup, checks and cleanup'
    elif workload == 'shadow-insert':
        page_label, host_label = 'page insertions only (zero = below clock resolution)', 'host including setup, checks and cleanup'
    elif workload == 'encoder-stream':
        page_label, host_label = 'page through consumption and close', 'host including polls'
    elif workload == 'stream-queue':
        page_label, host_label = 'page enqueue and close', 'host including consumption and polls'
    elif workload == 'stream-read':
        page_label, host_label = 'page consumption and close', 'host including enqueue and polls'
    elif workload == 'stream-pipe':
        page_label, host_label = 'page pipe through close and lock release', 'host including setup, checks and polls'
    elif workload == 'stream-write':
        page_label, host_label = 'page awaited writes and close', 'host including setup, checks and polls, excluding rejection control'
    elif workload == 'header-iteration':
        page_label, host_label = 'page iteration and checks', 'host including setup and checks, excluding mutation control'
    elif workload == 'text-joins':
        page_label, host_label = 'page text reads', 'host including fragment setup and exact checks'
    elif workload == 'text-append':
        page_label, host_label = 'page appends and length checks', 'host including setup and exact text check'
    elif workload in ('text-replace', 'text-replace-unpaired'):
        page_label, host_label = 'page replacements and substring checks', 'host including setup, text and Range checks'
    elif workload in ('text-normalize', 'normalize-runs'):
        page_label, host_label = 'page normalize', 'host including fragment setup and exact checks'
    elif workload == 'normalize-history':
        page_label, host_label = 'page normalize', 'host including setup, takeRecords, text and count checks'
    elif workload in ('split-tail', 'split-interior'):
        page_label, host_label = 'page splitText loop', 'host including fragment setup, sibling and Range checks'
    elif workload == 'html-serialization':
        page_label, host_label = 'page text writes, serialization and exact checks', 'host including HTML setup and checks'
    elif workload == 'xml-serialization':
        page_label, host_label = 'page attribute writes, serialization and exact checks', 'host including XML setup and checks'
    elif workload == 'blob-slices':
        page_label, host_label = 'page slice and awaited arrayBuffer reads', 'host including setup, verification and polls'
    elif workload == 'blob-stream':
        page_label, host_label = 'page awaited stream drain through EOF', 'host including setup, verification, isolation reread and polls'
    elif workload == 'blob-text':
        page_label, host_label = 'page awaited text reads and checks', 'host including setup, checks and polls'
    elif workload == 'cached-imports':
        page_label, host_label = 'page cached imports and checks', 'host including graph creation and polls'
        if cached_import_batches > 1:
            page_label, host_label = 'total ' + page_label, 'total ' + host_label
    elif workload == 'module-blockers':
        page_label, host_label = 'frame first script through load', 'host including markup, validation and polls'
    elif workload == 'shared-imports':
        page_label, host_label = 'page root imports and checks', 'host including graph setup and polls'
    elif workload == 'module-fanout':
        page_label, host_label = 'page graph creation, imports and checks', 'host including revocation and polls'
    elif workload == 'import-map-resolve':
        page_label, host_label = 'page resolution and checks', 'host excluding map/module setup'
    elif workload == 'module-url-resolve':
        page_label, host_label = 'page resolution and checks', 'host excluding setup and cleanup'
    elif workload == 'blob-range':
        page_label, host_label = 'page awaited Range fetch and arrayBuffer reads', 'host including setup, verification, revocation and polls'
    elif workload == 'worker-transfer':
        page_label, host_label = 'page through last reply', 'host including startup, verification, cleanup and polls'
    elif workload == 'idb-cursor':
        page_label, host_label = 'page both walks and checks', 'host including polls, excluding setup and deletion'
    elif workload in ('idb-put', 'idb-compound'):
        page_label, host_label = 'page puts through transaction completion', 'host including polls, excluding setup, verification and deletion'
    elif workload == 'idb-keys':
        page_label, host_label = 'page key reads and checks through transaction completion', 'host including polls, excluding setup and deletion'
    elif workload == 'idb-values':
        page_label, host_label = 'page value reads and checks through transaction completion', 'host including polls, excluding setup and deletion'
    elif workload == 'idb-names':
        page_label, host_label = 'page store name reads and checks', 'host excluding setup and deletion'
    elif workload == 'idb-index-names':
        page_label, host_label = 'page index name reads and checks', 'host excluding setup and deletion'
    elif workload == 'idb-metadata':
        page_label, host_label = 'page metadata checks through completion', 'host including polls, excluding setup and deletion'
    elif workload == 'idb-writers':
        page_label, host_label = 'page enqueue through final writer completion', 'host including polls, excluding setup and deletion'
    elif workload == 'idb-index':
        page_label, host_label = 'page index key reads and checks through transaction completion', 'host including polls, excluding setup and deletion'
    elif workload == 'response-read':
        page_label, host_label = 'page arrayBuffer consumption', 'host including setup, verification and polls'
    elif workload == 'css-adoption':
        page_label, host_label = 'page push/pop and return checks', 'host including identity and cascade checks'
    elif workload == 'css-rule-scan':
        page_label, host_label = 'page scans and checks', 'host including selector mutation checks'
    elif workload in ('closest-class', 'closest-id'):
        page_label, host_label = 'page closest calls and checks', 'host including attribute replacement'
    elif workload == 'editing-spaces':
        page_label, host_label = 'page insertions and input events', 'host including setup, text and caret checks and removal'
    elif workload == 'unlink-selection':
        page_label, host_label = 'page selections, unlinks and checks', 'host including setup, content checks and removal'
    elif workload == 'selection-font':
        page_label, host_label = 'page selections and checked font queries', 'host including setup, layout, selection check and removal'
    elif workload == 'article-edits':
        page_label, host_label = 'page highlights', 'host including setup, checks, transfer and removal'
    elif workload == 'editing-deletes':
        page_label, host_label = 'page deletions, events and final layout', 'host including setup, content and caret checks and removal'
    elif workload == 'range-clone':
        page_label, host_label = 'adaptive clone batch (variable calls)', 'host including setup and checks'
    elif workload == 'range-clone-rss':
        page_label, host_label = 'clone and retain', 'host excluding setup and checks'
    elif workload == 'range-delete':
        page_label, host_label = 'page deletions and checks', 'host including fragment setup and tail check'
    elif workload == 'range-delete-middle':
        page_label, host_label = 'page deletions and endpoint checks', 'host including fragment setup and survivor checks'
    elif workload == 'range-tail':
        page_label, host_label = 'page removals and endpoint checks', 'host including fragment setup and collapse check'
    elif workload == 'range-strings':
        page_label, host_label = 'adaptive batches (variable calls)', 'host including warmup calls'
    elif workload in NODE_BATCHES:
        page_label, host_label = 'page query loops', 'host including evaluation and result checks'
    elif workload == 'range-order':
        page_label, host_label = 'page range updates and comparisons', 'host including setup and reorder check'
    elif workload == 'editable-reads':
        page_label, host_label = 'page editability checks and ancestor writes', 'host including construction, reparenting and removal'
    elif workload in ('block-depth', 'block-width', 'wide-blocks'):
        page_label, host_label = 'page resizes and geometry checks', 'host including construction and removal'
    elif workload == 'form-validity':
        page_label, host_label = 'page value edits and validity checks', 'host including setup, invalidation/restoration controls and cleanup'
    elif workload == 'form-checks':
        page_label, host_label = 'page form checks', 'host including setup, repair and removal'
    elif workload == 'form-names':
        page_label, host_label = 'page named reads and checks', 'host including setup, mutation controls and cleanup'
    elif workload == 'named-controls':
        page_label, host_label = 'page live checkbox validation', 'host including setup, rename and removal'
    elif workload == 'document-title':
        page_label, host_label = 'page title checks and attribute writes', 'host including setup, moves and cleanup'
    elif workload == 'document-names':
        page_label, host_label = 'page own-key reads', 'host including setup, order checks, move and cleanup'
    elif workload == 'implicit-labels':
        page_label, host_label = 'page label checks and moves', 'host including setup, removal and cleanup'
    elif workload == 'hyperlinks':
        page_label, host_label = 'page hyperlink checks and base writes', 'host including setup and cleanup'
    elif workload == 'reflected-urls':
        page_label, host_label = 'page URL reads and mutations', 'host including inert document creation'
    elif workload == 'explicit-labels':
        page_label, host_label = 'page label checks and ID changes', 'host including setup, reorder and cleanup'
    elif workload == 'label-control':
        page_label, host_label = 'page control reads, ID mutations and checks (zero = below clock resolution)', 'host including replacement and removal checks, excluding setup'
    elif workload in ('font-check', 'font-repeat', 'font-subsets', 'font-overlap'):
        page_label, host_label = 'page font checks', 'host including setup and mutation checks'
    elif workload == 'font-demand':
        page_label, host_label = 'page insertion through ready and layout', 'host including polls and setup'
    elif workload == 'font-rules':
        page_label, host_label = 'page edits and size checks', 'host including evaluation'
    elif workload in ('css-style-churn', 'style-fragments'):
        page_label, host_label = 'page edits and cascade checks', 'host including evaluation'
    elif workload in ('srcset', 'srcset-short'):
        page_label, host_label = 'page through decode', 'host including polls'
    elif workload == 'frames':
        page_label, host_label = 'page through last load', 'host including polls and removal'
    for i in range(rounds):
        names = list(samples)
        offset = i % len(names)
        for name in names[offset:] + names[:offset]:
            with runners[name]() as (pid, evaluate, _):
                if workload == 'javascript-feed':
                    javascript_feed(evaluate, 2048)
                elif workload == 'javascript-feed-phases':
                    measure(evaluate, warmup=True)
                elif workload == 'row-phases':
                    row_phases(evaluate, 500)
                elif workload in ('range-clone', 'range-clone-rss'):
                    measure(evaluate, warmup=True)
                elif workload == 'range-strings':
                    if int(evaluate(RANGE_FIXTURE)) != 22:
                        raise RuntimeError('incomplete Range fixture')
                    measure = partial(range_strings, offset=i % len(RANGE_BATCHES))
                elif workload in NODE_BATCHES:
                    fixture = NODE_FIXTURE + '(' + json.dumps(workload == 'node-contains') + ')'
                    if json.loads(evaluate(fixture)) != list(NODE_BATCHES[workload]):
                        raise RuntimeError('incomplete node fixture')
                    measure = partial(node_queries, workload=workload, offset=i % len(NODE_BATCHES[workload]))
                    measure(evaluate, warmup=True)
                elif workload == 'evaluations':
                    evaluations(evaluate, 20)
                elif workload in COLLECTION_KEYS or workload in ('selected-index', 'option-index', 'table-edits'):
                    measure(evaluate, warmup=True)
                elif workload in ('token-noops', 'token-reads', 'token-writes', 'sparse-iterator', 'collection-ends', 'collection-attributes', 'radio-selection', 'meter-updates', 'meter-clamped', 'table-section-rows', 'table-section-rows-retained', 'cell-index', 'matrix-dictionary', 'slot-flatten', 'slot-wide', 'slot-bulk', 'caret-rects'):
                    measure(evaluate, warmup=True)
                elif workload == 'manual-slots':
                    manual_slots(evaluate, warmup=True)
                elif workload == 'slot-removal':
                    slot_removal(evaluate, warmup=True)
                elif workload in ('slot-append', 'slot-late', 'slot-pop', 'layout-reads', 'offset-sizes', 'inline-offsets', 'rect-lists', 'rect-all', 'inline-wrap',
                                  'scoped-controls', 'scoped-controls-clean', 'direct-deep', 'direct-wide',
                                  'text-repeat', 'text-reflow', 'row-reflow', 'order-cluster', 'order-distant', 'order-edges',
                                  'dirty-deep', 'dirty-shallow', 'id-queries', 'scoped-ids', 'duplicate-ids', 'sibling-order', 'connect-subtree', 'connect-replace', 'connect-policy',
                                  'scroll-offsets', 'scroll-reads', 'scroll-writes', 'scroll-pairs',
                                  'animation-seeks', 'animation-cancels', 'animation-samples', 'animation-replacement',
                                  'animation-steps', 'animation-sparse', 'named-spans', 'child-counts', 'receiver-pairs', 'receiver-pool'):
                    measure(evaluate, warmup=True)
                elif workload == 'shadow-insert':
                    shadow_insert(evaluate, warmup=True)
                elif workload == 'encoding':
                    encoding(evaluate, 100)
                elif workload == 'encoding-prefix':
                    encoding_prefix(evaluate, 32)
                elif workload == 'encoder-stream':
                    encoder_stream(evaluate, 2)
                elif workload in ('stream-queue', 'stream-read'):
                    measure(evaluate, 10)
                elif workload == 'stream-pipe':
                    stream_pipe(evaluate, 100)
                elif workload == 'stream-write':
                    stream_write(evaluate, 100)
                elif workload == 'header-iteration':
                    header_iteration(evaluate, 10)
                elif workload == 'blob-slices':
                    blob_slices(evaluate, 8)
                elif workload == 'blob-stream':
                    blob_stream(evaluate, 64 * 1024)
                elif workload == 'blob-text':
                    blob_text(evaluate, 8)
                elif workload == 'cached-imports':
                    cached_imports(evaluate, 20)
                elif workload == 'module-blockers':
                    module_blockers(evaluate, 64)
                    evaluate('document.querySelector("iframe").remove(); "removed"')
                elif workload == 'shared-imports':
                    shared_imports(evaluate, 10)
                elif workload == 'module-fanout':
                    module_fanout(evaluate, 10)
                elif workload in ('import-map-resolve', 'module-url-resolve'):
                    measure(evaluate, warmup=True)
                elif workload == 'blob-range':
                    blob_range(evaluate, 4)
                elif workload == 'clone':
                    structured_clone(evaluate, 100)
                elif workload == 'transfer':
                    structured_transfer(evaluate, 8)
                    evaluate('window.compareTransfer = null; "cleared"')
                elif workload == 'worker-transfer':
                    worker_transfer(evaluate, 4)
                elif workload == 'idb-cursor':
                    indexed_db(evaluate, 16)
                elif workload == 'idb-put':
                    indexed_db(evaluate, 8, mode='put')
                elif workload == 'idb-compound':
                    indexed_db(evaluate, 32, mode='compound')
                elif workload == 'idb-keys':
                    indexed_db(evaluate, 16, mode='keys')
                elif workload == 'idb-values':
                    indexed_db(evaluate, 16, mode='values')
                elif workload == 'idb-names':
                    indexed_db(evaluate, 256, mode='names')
                elif workload == 'idb-index-names':
                    indexed_db(evaluate, 256, mode='index-names')
                elif workload == 'idb-metadata':
                    indexed_db(evaluate, 16, mode='metadata')
                elif workload == 'idb-writers':
                    indexed_db(evaluate, 32, mode='writers')
                elif workload == 'idb-index':
                    indexed_db(evaluate, 32, mode='index')
                elif workload == 'response':
                    empty_responses(evaluate, 100)
                elif workload == 'response-read':
                    response_read(evaluate, 8)
                elif workload == 'urls':
                    urls(evaluate, 100)
                elif workload == 'hyperlinks':
                    hyperlinks(evaluate, 512)
                elif workload == 'reflected-urls':
                    reflected_urls(evaluate, 512)
                elif workload == 'query-appends':
                    query_appends(evaluate, 128)
                elif workload in ('query-sorts', 'query-resorts', 'xml-serialization', 'html-serialization', 'text-joins', 'text-normalize', 'normalize-runs', 'split-tail', 'split-interior', 'text-append', 'text-replace', 'text-replace-unpaired'):
                    measure(evaluate, warmup=True)
                elif workload == 'normalize-history':
                    measure(evaluate, warmup=True)
                    if evaluate('String(checkHistory() && delete window.checkHistory)') != 'true':
                        raise RuntimeError('incorrect warmup mutation history')
                elif workload == 'window-names':
                    window_names(evaluate, 5)
                    evaluate("document.querySelector('main').textContent = ''; delete window.compareWindowNames")
                elif workload == 'fragment-ids':
                    fragment_ids(evaluate, 100)
                    evaluate('delete window.compareFragmentIds')
                elif workload in ('closest-class', 'closest-id'):
                    measure(evaluate, 64)
                    evaluate('delete window.compareClosest')
                elif workload == 'selectors':
                    selectors(evaluate, 50)
                    evaluate('delete window.compareSelectors')
                elif workload == 'live-tags':
                    live_tags(evaluate, 80)
                    evaluate('delete window.compareLiveTags')
                elif workload == 'observer':
                    observer(evaluate, 100)
                    evaluate('window.compareObserverCleanup(); "cleared"')
                elif workload == 'observer-filter':
                    observer_filter(evaluate, 100)
                elif workload == 'observer-disconnect':
                    observer_disconnect(evaluate, 64)
                elif workload == 'text-writes':
                    text_writes(evaluate, 100)
                    evaluate('delete window.compareTextWrites')
                elif workload in ('css-adoption', 'empty-style', 'rule-presence', 'css-rule-scan', 'css-style-churn', 'computed-names',
                                  'inline-css-text', 'keyframe-writes', 'style-fragments', 'slotted-style',
                                  'font-check', 'font-repeat', 'font-subsets', 'font-overlap', 'font-demand', 'font-rules', 'string-churn', 'parsed-attributes', 'attribute-names', 'text-lengths',
                                  'text-siblings', 'text-arguments', 'nullable-arguments', 'replace-arguments', 'enum-arguments', 'enum-repeated', 'wide-getters', 'wide-setters'):
                    measure(evaluate, warmup=True)
                elif workload == 'listeners':
                    listeners(evaluate, 100)
                    evaluate('delete window.compareListeners')
                elif workload == 'input-events':
                    input_events(evaluate, 500)
                    evaluate("document.querySelector('main').textContent = ''; delete window.compareInputEvents")
                elif workload in ('file-lists', 'file-controls'):
                    measure(evaluate, 50)
                    if workload == 'file-controls':
                        evaluate("document.querySelector('main').textContent = ''")
                    evaluate('delete window.compareFileLists')
                elif workload == 'form-values':
                    form_values(evaluate, 20, 20)
                    evaluate("document.querySelector('main').textContent = ''; delete window.compareFormValues")
                elif workload in ('range-order', 'range-delete', 'range-tail', 'editing-spaces', 'editing-deletes', 'unlink-selection', 'selection-font'):
                    measure(evaluate, 320)
                elif workload == 'range-delete-middle':
                    measure(evaluate, 1)
                elif workload == 'article-edits':
                    measure(evaluate, 8)
                elif workload == 'editable-reads':
                    measure(evaluate, 2048)
                elif workload in ('block-depth', 'block-width', 'wide-blocks'):
                    measure(evaluate, 8)
                elif workload == 'form-validity':
                    form_validity(evaluate, 64, 16)
                elif workload == 'form-checks':
                    form_checks(evaluate, 8)
                elif workload == 'textarea-values':
                    textarea_values(evaluate, 10)
                    evaluate('delete window.compareTextareaValues')
                elif workload in ('textarea-entities', 'textarea-siblings', 'div-entities'):
                    measure(evaluate, warmup=True)
                    evaluate('delete window.entityHosts')
                elif workload in ('fractional', 'rotating-rects'):
                    measure(evaluate, 5000, offset=250000)
                    evaluate('delete window.compareFractional')
                elif workload == 'pattern-values':
                    pattern_values(evaluate, 100)
                    evaluate("document.querySelector('main').textContent = ''; delete window.comparePatternValues")
                elif workload == 'form-names':
                    form_names(evaluate, 128)
                elif workload == 'named-controls':
                    named_controls(evaluate, 100)
                elif workload == 'document-title':
                    document_title(evaluate, 32)
                elif workload == 'document-names':
                    document_names(evaluate, 64)
                elif workload == 'implicit-labels':
                    implicit_labels(evaluate, 128)
                elif workload == 'explicit-labels':
                    explicit_labels(evaluate, 128)
                elif workload == 'label-control':
                    label_control(evaluate, 256)
                    evaluate("document.querySelector('main').textContent = ''; delete window.compareLabelControl")
                elif workload == 'file-labels':
                    file_labels(evaluate, 4)
                    evaluate("document.querySelector('main').textContent = ''; delete window.compareFileLabels")
                elif workload == 'drag-files':
                    drag_files(evaluate, 8)
                    evaluate('delete window.compareDrag')
                elif workload == 'frames':
                    frames(evaluate, 3)
                elif workload == 'frame-size':
                    evaluate("document.body.appendChild(document.createElement('iframe')).height = '145'")
                    frame_size(evaluate, 1024)
                elif workload == 'frame-count':
                    total = evaluate('''(() => {
                        const root = document.querySelector('main');
                        for (let i = 0; i < 16; ++i) root.appendChild(document.createElement('iframe'));
                        let sum = 0;
                        for (let i = 0; i < 1000; ++i) sum += window.length;
                        return String(sum);
                    })()''')
                    if total != '16000':
                        raise RuntimeError(f'invalid frame count warmup: {total}')
                elif workload in ('srcset', 'srcset-short'):
                    measure(evaluate, warmup=True)
                    evaluate('window.srcsetImages = null; window.srcsetResult = null; "cleared"')
                elif workload in ('images', 'detached', 'collections', 'events', 'touch-lists', 'drag-events', 'handlers'):
                    measure(evaluate, 50)
                    if workload in ('events', 'touch-lists', 'drag-events'):
                        evaluate('window.compareEvents = null; "cleared"')
                    elif workload == 'handlers':
                        evaluate('window.compareHandlerButtons = null; window.compareHandlerCalls = null; "cleared"')
                else:
                    batch(evaluate, 500)
                if workload in ('rows', 'row-phases'):
                    evaluate("document.querySelector('main').textContent = ''")
                time.sleep(0.5)
                if pid is not None:
                    before, _ = tree_rss(pid)
                page, trip = 0, 0
                for _ in range(cached_import_batches if workload == 'cached-imports' else 1):
                    batch_page, batch_trip, *phases = measure(evaluate)
                    page += batch_page
                    trip += batch_trip
                time.sleep(0.5)
                sample = (page, trip, *phases)
                line = f'{name} {i+1}: {page_label} {page:.2f} ms, {host_label} {trip:.2f} ms'
                if workload == 'font-demand':
                    if '/fonts/Ahem.ttf?64-63' not in font_requests:
                        raise RuntimeError('used font was not requested')
                    line += f', {len(font_requests)} font requests'
                    font_requests.clear()
                if pid is not None:
                    after, processes = tree_rss(pid)
                    sample += (before, after, after - before)
                    line += f', tree RSS {before:.1f} -> {after:.1f} MiB (PIDs: {processes})'
                if workload == 'normalize-history' and evaluate('String(checkHistory())') != 'true':
                    raise RuntimeError('incorrect mutation history after sampling')
                if workload == 'range-clone-rss' and int(evaluate('checkClones()')) != 8192:
                    raise RuntimeError('incorrect retained clone count after sampling')
                print(line, flush=True)
                samples[name].append(sample)

    print('Median [min, max]; all batches validated. No launch, top-level navigation or paint timing.')
    print('Summed RSS can double-count shared pages: standalone renderer vs whole headless browser.')
    phases = {'row-phases': ROW_PHASES, 'row-reflow': ('construction', 'first layout'),
              'javascript-feed-phases': FEED_PHASES,
              'form-checks': ('valid checks', 'invalid checks and events')}.get(workload, ())
    labels = [label + ' ms' for label in (page_label, host_label, *phases)]
    if workload == 'range-clone':
        labels.extend(('clone µs/call', 'calls'))
    if workload == 'range-strings':
        labels.extend(f'{key} µs/call' for key in RANGE_BATCHES)
    if workload == 'selected-index':
        labels.extend(('mixed writes and reads ms', 'steady tail ms', 'steady empty ms', 'steady head ms'))
    if workload in NODE_BATCHES:
        labels.extend(f'{key} ({calls:,} calls) ms' for key, (calls, _) in NODE_BATCHES[workload].items())
    labels.extend(('warm RSS MiB', 'loaded RSS MiB', 'RSS change MiB'))
    for name, runs in samples.items():
        print(name)
        for label, values in zip(labels, zip(*runs)):
            print(f'  {label}: {median(values):.2f} [{min(values):.2f}, {max(values):.2f}]')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary')
    workloads = parser.add_mutually_exclusive_group()
    workloads.add_argument('--javascript-feed', dest='workload', action='store_const', const='javascript-feed',
                           help='check pure JavaScript feed processing without DOM or layout')
    workloads.add_argument('--javascript-feed-phases', dest='workload', action='store_const', const='javascript-feed-phases',
                           help='report median parse, filter, sort and format times for five calls to one feed function')
    workloads.add_argument('--row-phases', dest='workload', action='store_const', const='row-phases',
                           help='group the row workload by operation and report each phase separately')
    workloads.add_argument('--indexed', dest='workload', action='store_const', const='indexed',
                           help='measure NodeList reads on the warmup DOM')
    workloads.add_argument('--list-search', dest='workload', action='store_const', const='list-search',
                           help='search a static NodeList before and after overriding its length getter')
    workloads.add_argument('--list-properties', dest='workload', action='store_const', const='list-properties',
                           help='alternate unique missing names and length on a static NodeList')
    workloads.add_argument('--child-growth', dest='workload', action='store_const', const='child-growth',
                           help='read a live childNodes list after each of 4,096 mixed text and element appends')
    workloads.add_argument('--collection-names', dest='workload', action='store_const', const='collection-names',
                           help='check namedItem hits and misses on live children while changing the last ID')
    for key, (n, mode, reads) in COLLECTION_KEYS.items():
        workloads.add_argument('--' + key, dest='workload', action='store_const', const=key,
                               help=f'check {reads:,} HTMLCollection ownKeys calls on {n:,} children ({mode})')
    workloads.add_argument('--token-writes', dest='workload', action='store_const', const='token-writes',
                           help='check mixed 512-argument classList.add and remove calls on 96 detached elements')
    workloads.add_argument('--token-noops', dest='workload', action='store_const', const='token-noops',
                           help='check forced toggle and absent replace without writing a live class list')
    workloads.add_argument('--token-reads', dest='workload', action='store_const', const='token-reads',
                           help='check length, item and contains on a 256-token class list, then replace and remove the attribute')
    workloads.add_argument('--sparse-iterator', dest='workload', action='store_const', const='sparse-iterator',
                           help='scan sparse text nodes forward and backward with NodeIterator, checking identities and exhaustion')
    workloads.add_argument('--collection-ends', dest='workload', action='store_const', const='collection-ends',
                           help='read 4,096 class matches from alternating ends inward, timing indexed identity and length checks; verify bounds and mutations outside page timing')
    workloads.add_argument('--collection-attributes', dest='workload', action='store_const', const='collection-attributes',
                           help='write data-noise 4,096 times on a nonmatching b, checking class collection tail identity and length after each write; verify bounds and mutations outside page timing')
    workloads.add_argument('--selected-index', dest='workload', action='store_const', const='selected-index',
                           help='check selectedIndex after writes and during steady tail, empty and head reads')
    workloads.add_argument('--radio-selection', dest='workload', action='store_const', const='radio-selection',
                           help='cycle through a required radio group, checking selection and validity')
    workloads.add_argument('--meter-updates', dest='workload', action='store_const', const='meter-updates',
                           help='write and read a connected meter across all three regions')
    workloads.add_argument('--meter-clamped', dest='workload', action='store_const', const='meter-clamped',
                           help='vary the raw meter value while its visible fill remains clamped')
    workloads.add_argument('--table-edits', dest='workload', action='store_const', const='table-edits',
                           help='slide a 4,096-row table forward and back, checking every entry after each phase')
    workloads.add_argument('--table-section-rows', dest='workload', action='store_const', const='table-section-rows',
                           help='repeat tbody.rows length and tail item checks 512 times on 128 rows; validate live mutations outside page timing')
    workloads.add_argument('--table-section-rows-retained', dest='workload', action='store_const', const='table-section-rows-retained',
                           help='run the table section rows comparison with one retained collection instead of repeated getters')
    workloads.add_argument('--cell-index', dest='workload', action='store_const', const='cell-index',
                           help='walk cellIndex forward and backward across a detached row of 1,024 cells')
    workloads.add_argument('--option-index', dest='workload', action='store_const', const='option-index',
                           help='walk index forward and backward across 1,024 retained direct and grouped options')
    workloads.add_argument('--collapsed-ranges', dest='workload', action='store_const', const='collapsed-ranges',
                           help='check collapsed range geometry among 512 hidden siblings')
    workloads.add_argument('--caret-rects', dest='workload', action='store_const', const='caret-rects',
                           help='read saved caret geometry and check it follows layout changes')
    workloads.add_argument('--range-bounds', dest='workload', action='store_const', const='range-bounds',
                           help='check the bounding rectangle of a shrinking selection across 512 text rows')
    workloads.add_argument('--range-text', dest='workload', action='store_const', const='range-text',
                           help='read whole-node Range bounds on a long uppercase line')
    workloads.add_argument('--range-prefix', dest='workload', action='store_const', const='range-prefix',
                           help='read a short selection at the start of a long uppercase line')
    workloads.add_argument('--range-suffix', dest='workload', action='store_const', const='range-suffix',
                           help='read a short selection at the end of a long ASCII line')
    workloads.add_argument('--registry-parse', dest='workload', action='store_const', const='registry-parse',
                           help='parse ordinary HTML after populating the custom element registry')
    workloads.add_argument('--registry-names', dest='workload', action='store_const', const='registry-names',
                           help='look up registered and unknown custom element constructors')
    workloads.add_argument('--registry-upgrades', dest='workload', action='store_const', const='registry-upgrades',
                           help='register custom elements after parsing a large document')
    workloads.add_argument('--matrix-dictionary', dest='workload', action='store_const', const='matrix-dictionary',
                           help='convert DOMMatrixInit dictionaries and check inherited getter calls and translations')
    workloads.add_argument('--slot-flatten', dest='workload', action='store_const', const='slot-flatten',
                           help='time 8,192 flattened reads of four selected nodes among 512 unrelated host children; verify nested fallback and named/manual assignment mutations')
    workloads.add_argument('--slot-wide', dest='workload', action='store_const', const='slot-wide',
                           help='time 4,096 flattened reads of 128 selected nodes with the same mutation controls')
    workloads.add_argument('--slot-bulk', dest='workload', action='store_const', const='slot-bulk',
                           help='time 128 flattened reads of 2,048 selected nodes with the same mutation controls')
    workloads.add_argument('--manual-slots', dest='workload', action='store_const', const='manual-slots',
                           help='reassign four nodes between two manual slots among 512 unrelated slots')
    workloads.add_argument('--slot-renames', dest='workload', action='store_const', const='slot-renames',
                           help='alternate duplicate and unique slot names with immediate assignment checks')
    workloads.add_argument('--slot-removal', dest='workload', action='store_const', const='slot-removal',
                           help='time 128 precreated leaf slot removals with same-name successors and 128 populated unrelated slots; verify all assignments before and after page timing')
    workloads.add_argument('--slot-append', dest='workload', action='store_const', const='slot-append',
                           help='append 512 precreated light children with immediate assignedSlot checks')
    workloads.add_argument('--slot-late', dest='workload', action='store_const', const='slot-late',
                           help='set slot names after appending 512 unassigned children and check order')
    workloads.add_argument('--slot-pop', dest='workload', action='store_const', const='slot-pop',
                           help='remove 512 assigned light children from the front, middle and tail')
    workloads.add_argument('--shadow-insert', dest='workload', action='store_const', const='shadow-insert',
                           help='time 256 slot-free shadow-tree insertions separately from cleanup, with 512 preexisting internal nodes, 16 named slots and 128 light children')
    workloads.add_argument('--child-reorder', dest='workload', action='store_const', const='child-reorder',
                           help='read the penultimate child after moving the last child to the front')
    workloads.add_argument('--text-tail', dest='workload', action='store_const', const='text-tail',
                           help='edit an ASCII suffix after non-BMP characters and check live range offsets')
    workloads.add_argument('--live-length', dest='workload', action='store_const', const='live-length',
                           help='read one live collection across alternating appends and removals')
    workloads.add_argument('--strings', dest='workload', action='store_const', const='strings',
                           help='measure repeated attribute and text reads on the warmup DOM')
    workloads.add_argument('--attribute-names', dest='workload', action='store_const', const='attribute-names',
                           help='check repeated and alternating-case getAttribute hits and misses on HTML and SVG')
    workloads.add_argument('--parsed-attributes', dest='workload', action='store_const', const='parsed-attributes',
                           help='read distinct parsed attribute values without timing the parser or setters')
    workloads.add_argument('--string-churn', dest='workload', action='store_const', const='string-churn',
                           help='replace and read back distinct Latin-1 values on one detached element')
    workloads.add_argument('--text-joins', dest='workload', action='store_const', const='text-joins',
                           help='read a 4,096-node fragment with surrogate pairs split across adjacent text nodes')
    workloads.add_argument('--text-normalize', dest='workload', action='store_const', const='text-normalize',
                           help='merge split surrogate pairs and check surviving text and node identity')
    workloads.add_argument('--text-append', dest='workload', action='store_const', const='text-append',
                           help='append Unicode chunks and check each UTF-16 length and the final content')
    workloads.add_argument('--text-replace', dest='workload', action='store_const', const='text-replace',
                           help='replace a short prefix while preserving a Unicode tail and live Range')
    workloads.add_argument('--text-replace-unpaired', dest='workload', action='store_const', const='text-replace-unpaired',
                           help='repeat the same edits with lone high surrogates in the untouched tail')
    workloads.add_argument('--normalize-runs', dest='workload', action='store_const', const='normalize-runs',
                           help='merge separated text runs and check live Range endpoints')
    workloads.add_argument('--normalize-history', dest='workload', action='store_const', const='normalize-history',
                           help='retain observer records through the RSS sample and then check every old value')
    workloads.add_argument('--split-tail', dest='workload', action='store_const', const='split-tail',
                           help='split a final text node repeatedly and verify the live Range follows it')
    workloads.add_argument('--split-interior', dest='workload', action='store_const', const='split-interior',
                           help='repeat the tail split workload before a trailing comment')
    workloads.add_argument('--html-serialization', dest='workload', action='store_const', const='html-serialization',
                           help='serialize 256 HTML paragraphs 16 times and check every escaped result')
    workloads.add_argument('--xml-serialization', dest='workload', action='store_const', const='xml-serialization',
                           help='serialize 4,096 cloned XML children 8 times, changing a root attribute and checking the complete escaped output each time')
    workloads.add_argument('--evaluations', dest='workload', action='store_const', const='evaluations',
                           help='measure 200 sequential host-to-page calls and validate the counter after each')
    workloads.add_argument('--encoding', dest='workload', action='store_const', const='encoding',
                           help='measure validated TextEncoder.encodeInto with offset views and UTF-8 boundaries')
    workloads.add_argument('--encoding-prefix', dest='workload', action='store_const', const='encoding-prefix',
                           help='encode long strings into tiny offset views, checking every count and byte')
    workloads.add_argument('--encoder-stream', dest='workload', action='store_const', const='encoder-stream',
                           help='write and consume 32 sequential 8 KiB ASCII chunks through TextEncoderStream, validating every byte and close')
    workloads.add_argument('--stream-queue', dest='workload', action='store_const', const='stream-queue',
                           help='enqueue 100 integers into each of 200 default ReadableStreams, validating desiredSize, close and consumed checksum')
    workloads.add_argument('--stream-read', dest='workload', action='store_const', const='stream-read',
                           help='consume and check 20,000 integers from 200 prefilled default ReadableStreams through close, excluding enqueue from page timing')
    workloads.add_argument('--stream-pipe', dest='workload', action='store_const', const='stream-pipe',
                           help='pipe 5,000 prefilled integers to a WritableStream with a Promise microtask stall every 100 chunks, checking order, count, close and released locks')
    workloads.add_argument('--stream-write', dest='workload', action='store_const', const='stream-write',
                           help='await 5,000 public writer.write(i) calls and close, checking FIFO, checksum, terminal locks and a separate untimed rejection-identity control')
    workloads.add_argument('--header-iteration', dest='workload', action='store_const', const='header-iteration',
                           help='iterate 100 times over 64 reverse-inserted ASCII Headers names, checking sorted order and combined duplicate values; append/set/delete between next calls checked outside both timers')
    workloads.add_argument('--blob-slices', dest='workload', action='store_const', const='blob-slices',
                           help='read 128 distinct 4 KiB direct/nested slices from one pre-created 8 MiB Blob; verify every byte and mutation isolation outside page timing')
    workloads.add_argument('--blob-stream', dest='workload', action='store_const', const='blob-stream',
                           help='drain one pre-created 8 MiB Blob through stream().getReader() to EOF with arbitrary chunking; check every byte, repeated EOF and mutation isolation outside page timing')
    workloads.add_argument('--blob-text', dest='workload', action='store_const', const='blob-text',
                           help='await 100 text() reads from one 64 KiB Blob with UTF-8 BOM, non-ASCII and malformed bytes, checking the full output each time')
    workloads.add_argument('--cached-imports', dest='workload', action='store_const', const='cached-imports',
                           help='reimport a loaded module graph and verify live bindings and namespace identity')
    workloads.add_argument('--module-blockers', dest='workload', action='store_const', const='module-blockers',
                           help='load 16,384 ordered inline modules and verify execution before DOMContentLoaded')
    workloads.add_argument('--shared-imports', dest='workload', action='store_const', const='shared-imports',
                           help='import fresh roots sharing an already linked 256-leaf graph')
    workloads.add_argument('--module-fanout', dest='workload', action='store_const', const='module-fanout',
                           help='issue 16 concurrent imports per fresh Blob graph; verify namespace and rejection identity and single evaluation')
    workloads.add_argument('--import-map-resolve', dest='workload', action='store_const', const='import-map-resolve',
                           help='resolve 1,024 fresh bare import-map keys 10 times each in an inline module, checking every URL; map/module setup outside both timers, no fetches')
    workloads.add_argument('--module-url-resolve', dest='workload', action='store_const', const='module-url-resolve',
                           help='resolve 20,000 unique relative specifiers from a long inline module base, checking every URL; no import map or fetches')
    workloads.add_argument('--blob-range', dest='workload', action='store_const', const='blob-range',
                           help='await 64 fetch Range and arrayBuffer reads of distinct 4 KiB ranges from one pre-created 8 MiB Blob URL; check status, lengths, Content-Range and bytes outside page timing, then revoke in finally')
    workloads.add_argument('--clone', dest='workload', action='store_const', const='clone',
                           help='measure validated structuredClone with cycles, shared references and copied buffers')
    workloads.add_argument('--transfer', dest='workload', action='store_const', const='transfer',
                           help='transfer one 1 MiB ArrayBuffer 128 times and validate detachment, graph identity and mutations')
    workloads.add_argument('--worker-transfer', dest='workload', action='store_const', const='worker-transfer',
                           help='transfer one 1 MiB ArrayBuffer through 64 sequential worker round trips, checking detachment, aliased view and data')
    workloads.add_argument('--idb-cursor', dest='workload', action='store_const', const='idb-cursor',
                           help='walk 256 IndexedDB records of 8 KiB with openKeyCursor ascending and openCursor descending; setup and deletion outside both timers')
    workloads.add_argument('--idb-put', dest='workload', action='store_const', const='idb-put',
                           help='queue 128 success-chained out-of-line key puts of 64 KiB aliased typed array objects in one transaction through completion; setup, stored byte/alias verification and deletion outside both timers')
    workloads.add_argument('--idb-compound', dest='workload', action='store_const', const='idb-compound',
                           help='queue 4,096 puts with inline id and numeric [tag, id] index through transaction completion; verify order and values outside both timers')
    workloads.add_argument('--idb-keys', dest='workload', action='store_const', const='idb-keys',
                           help='make 64 sequential getAllKeys calls on 128 preseeded records with 64 KiB value payloads, checking every key each time; setup and deletion outside both timers')
    workloads.add_argument('--idb-values', dest='workload', action='store_const', const='idb-values',
                           help='make 32 sequential getAll calls on 128 nested objects, checking fields, aliases and independent clones each time; setup and deletion outside both timers')
    workloads.add_argument('--idb-names', dest='workload', action='store_const', const='idb-names',
                           help='read objectStoreNames 4,096 times over 64 stores; check UTF-16 order and schema snapshots outside both timers')
    workloads.add_argument('--idb-index-names', dest='workload', action='store_const', const='idb-index-names',
                           help='read indexNames 4,096 times on one store with 64 indexes; check UTF-16 order and schema snapshots outside both timers')
    workloads.add_argument('--idb-metadata', dest='workload', action='store_const', const='idb-metadata',
                           help='check store and index metadata in 256 serial readonly transactions through completion')
    workloads.add_argument('--idb-writers', dest='workload', action='store_const', const='idb-writers',
                           help='queue 512 empty writers on one store and check every completion in order')
    workloads.add_argument('--idb-index', dest='workload', action='store_const', const='idb-index',
                           help='check 512 sequential IDBIndex.getKey calls with duplicate tags and misses through transaction completion; setup and deletion outside both timers')
    workloads.add_argument('--response', dest='workload', action='store_const', const='response',
                           help='measure empty Response creation and validate null body and status')
    workloads.add_argument('--response-read', dest='workload', action='store_const', const='response-read',
                           help='consume 1,024 offset 8 KiB Uint8Array chunks through Response.arrayBuffer(), verifying every byte outside page timing')
    workloads.add_argument('--urls', dest='workload', action='store_const', const='urls',
                           help='measure URL construction and validate string fields without reading searchParams')
    workloads.add_argument('--hyperlinks', dest='workload', action='store_const', const='hyperlinks',
                           help='read live anchor and area URL fields across document base changes')
    workloads.add_argument('--reflected-urls', dest='workload', action='store_const', const='reflected-urls',
                           help='check reflected URL attributes across independent base and attribute changes')
    workloads.add_argument('--query-appends', dest='workload', action='store_const', const='query-appends',
                           help='append 2,048 URL-backed query pairs and verify the complete serialized URL')
    workloads.add_argument('--query-sorts', dest='workload', action='store_const', const='query-sorts',
                           help='repeat sort on an ordered URL query and check its serialized pairs')
    workloads.add_argument('--query-resorts', dest='workload', action='store_const', const='query-resorts',
                           help='move the first query pair to the end before four out of five sorts')
    workloads.add_argument('--window-names', dest='workload', action='store_const', const='window-names',
                           help='measure 10,000 live window[name] reads and validate identity, ID changes and removal')
    workloads.add_argument('--fragment-ids', dest='workload', action='store_const', const='fragment-ids',
                           help='measure 10,000 detached fragment ID reads and validate identity, duplicate order, removal and ID mutation')
    workloads.add_argument('--collections', dest='workload', action='store_const', const='collections',
                           help='measure creation and indexed reads of distinct querySelectorAll results')
    workloads.add_argument('--live-tags', dest='workload', action='store_const', const='live-tags',
                           help='repeat detached getElementsByTagName calls and validate indexed identities and prior live results after mutations')
    workloads.add_argument('--observer', dest='workload', action='store_const', const='observer',
                           help='change unrelated detached text data 10,000 times at depth 100 with a live MutationObserver and validate records')
    workloads.add_argument('--observer-filter', dest='workload', action='store_const', const='observer-filter',
                           help='time deep text writes under an attributes-only subtree observer and check characterData delivery with and without subtree')
    workloads.add_argument('--observer-disconnect', dest='workload', action='store_const', const='observer-disconnect',
                           help='disconnect a MutationObserver from 8,192 nodes and check pending and future records')
    workloads.add_argument('--text-lengths', dest='workload', action='store_const', const='text-lengths',
                           help='read live text lengths across replacements and astral appends')
    workloads.add_argument('--text-siblings', dest='workload', action='store_const', const='text-siblings',
                           help='read textContent across 128 Text siblings and check nested subtree boundaries and mutations')
    workloads.add_argument('--wide-getters', dest='workload', action='store_const', const='wide-getters',
                           help='check wide Text.data reads and retained strings with unpaired surrogates')
    workloads.add_argument('--wide-setters', dest='workload', action='store_const', const='wide-setters',
                           help='alternate valid and unpaired endings on a long Text.data write')
    workloads.add_argument('--text-arguments', dest='workload', action='store_const', const='text-arguments',
                           help='write 16,384 unique 1,024-unit ASCII, Latin-1 and wide values to one Text node and check lengths')
    workloads.add_argument('--nullable-arguments', dest='workload', action='store_const', const='nullable-arguments',
                           help='check nullable conversion and write 16,384 unique strings through Text.textContent')
    workloads.add_argument('--replace-arguments', dest='workload', action='store_const', const='replace-arguments',
                           help='replace one text node’s contents with 16,384 unique strings and check lengths')
    workloads.add_argument('--enum-arguments', dest='workload', action='store_const', const='enum-arguments',
                           help='check XMLHttpRequest.responseType after 100,000 distinct invalid writes')
    workloads.add_argument('--enum-repeated', dest='workload', action='store_const', const='enum-repeated',
                           help='repeat one invalid responseType value with the same preallocated input pool')
    workloads.add_argument('--text-writes', dest='workload', action='store_const', const='text-writes',
                           help='set data on 15,000 distinct preallocated detached text nodes without ranges, then validate values and a positive live Range')
    workloads.add_argument('--css-adoption', dest='workload', action='store_const', const='css-adoption',
                           help='push and pop a constructed stylesheet 200 times over 64 retained sheets, then verify identities and cascade')
    workloads.add_argument('--empty-style', dest='workload', action='store_const', const='empty-style',
                           help='clear an empty style element repeatedly, then check real stylesheet and child mutations')
    workloads.add_argument('--rule-presence', dest='workload', action='store_const', const='rule-presence',
                           help='check 32,768 CSS rule indices without reading the corresponding values')
    workloads.add_argument('--css-rule-scan', dest='workload', action='store_const', const='css-rule-scan',
                           help='scan 256 retained selectors and declarations 50 times and check selector mutation')
    workloads.add_argument('--font-check', dest='workload', action='store_const', const='font-check',
                           help='alternate 8,192 unloaded font family hits with 8,192 misses, then verify mutations')
    workloads.add_argument('--font-demand', dest='workload', action='store_const', const='font-demand',
                           help='measure font requests and layout readiness with one of 64 families in use')
    workloads.add_argument('--font-rules', dest='workload', action='store_const', const='font-rules',
                           help='insert and delete font rules beside a large unchanged stylesheet')
    workloads.add_argument('--font-repeat', dest='workload', action='store_const', const='font-repeat',
                           help='check one shorthand repeatedly with alternating Unicode coverage, then verify mutations')
    workloads.add_argument('--font-subsets', dest='workload', action='store_const', const='font-subsets',
                           help='check 4,096 hit/miss pairs across 512 Unicode subsets of one family, then verify mutations')
    workloads.add_argument('--font-overlap', dest='workload', action='store_const', const='font-overlap',
                           help='check overlapping ranges on 512 faces, then verify single-face mutations')
    workloads.add_argument('--inline-css-text', dest='workload', action='store_const', const='inline-css-text',
                           help='check inline cssText across 64 mutations, raw style cloning and removal')
    workloads.add_argument('--style-fragments', dest='workload', action='store_const', const='style-fragments',
                           help='edit a fragmented style block and check the cascade after every write')
    workloads.add_argument('--keyframe-writes', dest='workload', action='store_const', const='keyframe-writes',
                           help='alternate equivalent keyframe selectors and check a live paused animation')
    workloads.add_argument('--computed-names', dest='workload', action='store_const', const='computed-names',
                           help='enumerate computed style 50 times with 512 custom properties and verify every name')
    workloads.add_argument('--slotted-style', dest='workload', action='store_const', const='slotted-style',
                           help='read a retained computed property name below a slotted subtree')
    workloads.add_argument('--css-style-churn', dest='workload', action='store_const', const='css-style-churn',
                           help='insert and remove 1,600 unique stylesheets and check the cascade after every change')
    workloads.add_argument('--selectors', dest='workload', action='store_const', const='selectors',
                           help='repeat four complex selectors on a tiny detached DOM and validate querySelector/matches/closest after mutations')
    workloads.add_argument('--closest-class', dest='workload', action='store_const', const='closest-class',
                           help='check shallow and deep closest class hits and misses before and after class replacement')
    workloads.add_argument('--closest-id', dest='workload', action='store_const', const='closest-id',
                           help='check shallow and deep closest ID hits and misses before and after ID replacement')
    workloads.add_argument('--events', dest='workload', action='store_const', const='events',
                           help='measure real Event construction and validate identity, values and own isTrusted descriptors')
    workloads.add_argument('--listeners', dest='workload', action='store_const', const='listeners',
                           help='dispatch one reusable Event 20,000 times to function and object listeners and validate every call')
    workloads.add_argument('--input-events', dest='workload', action='store_const', const='input-events',
                           help='dispatch 10,000 synthetic mousemoves on connected text inputs and check delivery, values, selection and validity')
    workloads.add_argument('--drag-events', dest='workload', action='store_const', const='drag-events',
                           help='measure 5,000 retained createEvent DragEvents and validate their defaults')
    workloads.add_argument('--touch-lists', dest='workload', action='store_const', const='touch-lists',
                           help='measure 5,000 retained TouchEvent constructors without timed TouchList reads')
    workloads.add_argument('--file-lists', dest='workload', action='store_const', const='file-lists',
                           help='create 2,000 detached file inputs and read their empty FileLists')
    workloads.add_argument('--file-controls', dest='workload', action='store_const', const='file-controls',
                           help='repeat --file-lists with insertion into the document inside the timer')
    workloads.add_argument('--form-values', dest='workload', action='store_const', const='form-values',
                           help='assign connected text/password values 200,000 times, 90%% unchanged, checking selection and dirty flags')
    workloads.add_argument('--editing-spaces', dest='workload', action='store_const', const='editing-spaces',
                           help='insert alternating spaces and letters in a long editable text node')
    workloads.add_argument('--unlink-selection', dest='workload', action='store_const', const='unlink-selection',
                           help='unlink individual selections at the start of a large editing host')
    workloads.add_argument('--selection-font', dest='workload', action='store_const', const='selection-font',
                           help='query the first selected font near the end of a wide editing host')
    workloads.add_argument('--article-edits', dest='workload', action='store_const', const='article-edits',
                           help='highlight selected phrases in a connected editable article')
    workloads.add_argument('--editing-deletes', dest='workload', action='store_const', const='editing-deletes',
                           help='delete 64 characters in a long editable run and force final layout')
    workloads.add_argument('--range-clone', dest='workload', action='store_const', const='range-clone',
                           help='clone two middle children of a detached 2,048-child root')
    workloads.add_argument('--range-clone-rss', dest='workload', action='store_const', const='range-clone-rss',
                           help='retain and check 8,192 two-child Range clones across RSS sampling')
    workloads.add_argument('--range-delete', dest='workload', action='store_const', const='range-delete',
                           help='delete small ranges near the start of a wide sibling list')
    workloads.add_argument('--range-delete-middle', dest='workload', action='store_const', const='range-delete-middle',
                           help='delete pairs at offset 256 in 32 independent fragments and check survivor order')
    workloads.add_argument('--range-tail', dest='workload', action='store_const', const='range-tail',
                           help='remove the last child repeatedly and check a live Range after each removal')
    workloads.add_argument('--range-strings', dest='workload', action='store_const', const='range-strings',
                           help='time checked Range.toString() calls across Unicode text and collapsed boundaries')
    workloads.add_argument('--node-contains', dest='workload', action='store_const', const='node-contains',
                           help='compare containment for leaves, ancestors and unrelated subtrees')
    workloads.add_argument('--node-equality', dest='workload', action='store_const', const='node-equality',
                           help='compare self equality with equal and unequal copies of a product list')
    workloads.add_argument('--range-order', dest='workload', action='store_const', const='range-order',
                           help='compare moving range boundaries near the end of a wide sibling list')
    workloads.add_argument('--editable-reads', dest='workload', action='store_const', const='editable-reads',
                           help='check 16,384 isContentEditable reads across ancestor changes and reparenting')
    workloads.add_argument('--block-depth', dest='workload', action='store_const', const='block-depth',
                           help='resize a 48-level narrow block tree 128 times and check geometry')
    workloads.add_argument('--block-width', dest='workload', action='store_const', const='block-width',
                           help='resize eight 12-level block branches 128 times and check geometry')
    workloads.add_argument('--wide-blocks', dest='workload', action='store_const', const='wide-blocks',
                           help='resize 4,096 flat block siblings and check every row plus positioned markers')
    workloads.add_argument('--form-validity', dest='workload', action='store_const', const='form-validity',
                           help='make 2,048 distinct nonempty required text value edits in a 256-input form and fieldset, checking :valid and untimed invalidation/restoration')
    workloads.add_argument('--form-checks', dest='workload', action='store_const', const='form-checks',
                           help='validate a form with 128 nested inputs before and after making two fields invalid')
    workloads.add_argument('--textarea-values', dest='workload', action='store_const', const='textarea-values',
                           help='repeat 200 equal 64 KiB multiline textarea writes, checking selection, normalization and dirty state')
    workloads.add_argument('--textarea-entities', dest='workload', action='store_const', const='textarea-entities',
                           help='parse mixed text and entities into one textarea per fragment')
    workloads.add_argument('--textarea-siblings', dest='workload', action='store_const', const='textarea-siblings',
                           help='split the same text across 16 sibling textareas per fragment')
    workloads.add_argument('--div-entities', dest='workload', action='store_const', const='div-entities',
                           help='parse the same mixed text into a div without an editor')
    workloads.add_argument('--fractional', dest='workload', action='store_const', const='fractional',
                           help='write and read 250,000 distinct DOMRect.x values ending in .25, checking the sum and final value')
    workloads.add_argument('--rotating-rects', dest='workload', action='store_const', const='rotating-rects',
                           help='repeat --fractional across 8 rectangles, checking the sum and each final x value')
    workloads.add_argument('--pattern-values', dest='workload', action='store_const', const='pattern-values',
                           help='change a connected text input value 20,000 times and read patternMismatch on its retained validity state')
    workloads.add_argument('--form-names', dest='workload', action='store_const', const='form-names',
                           help='repeat singleton, missing and duplicate form[name] reads 8,192 times each; check identities, duplicate contents and untimed mutations without requiring list identity')
    workloads.add_argument('--named-controls', dest='workload', action='store_const', const='named-controls',
                           help='validate a live getElementsByName checkbox group repeatedly')
    workloads.add_argument('--document-title', dest='workload', action='store_const', const='document-title',
                           help='read absent, late and early titles across unrelated attribute writes')
    workloads.add_argument('--document-names', dest='workload', action='store_const', const='document-names',
                           help='enumerate document own keys and verify tree order across 1,024 named forms')
    workloads.add_argument('--implicit-labels', dest='workload', action='store_const', const='implicit-labels',
                           help='read retained labels while moving an id-less input between wrapping labels')
    workloads.add_argument('--explicit-labels', dest='workload', action='store_const', const='explicit-labels',
                           help='read retained labels while switching a connected input between two IDs')
    workloads.add_argument('--label-control', dest='workload', action='store_const', const='label-control',
                           help='check repeated label.control hit identities and null misses among 512 unrelated nodes with ID mutations')
    workloads.add_argument('--file-labels', dest='workload', action='store_const', const='file-labels',
                           help='toggle multiple 10,000 times on 100 connected empty file inputs and check flags and FileList identity')
    workloads.add_argument('--drag-files', dest='workload', action='store_const', const='drag-files',
                           help='read file metadata 256 times from the same drag data store')
    workloads.add_argument('--handlers', dest='workload', action='store_const', const='handlers',
                           help='measure detached buttons with identical onclick attributes and invoke every fifth handler directly')
    workloads.add_argument('--frames', dest='workload', action='store_const', const='frames',
                           help='navigate one iframe through 50 local documents, then remove it')
    workloads.add_argument('--inline-offsets', dest='workload', action='store_const', const='inline-offsets',
                           help='read offsets inside a multiline inline across padding changes')
    workloads.add_argument('--rect-lists', dest='workload', action='store_const', const='rect-lists',
                           help='read the first and last client rectangles on 4,096 lines')
    workloads.add_argument('--rect-all', dest='workload', action='store_const', const='rect-all',
                           help='read every Element and Range client rectangle on 4,096 lines')
    workloads.add_argument('--inline-wrap', dest='workload', action='store_const', const='inline-wrap',
                           help='wrap 4,096 inline siblings at two widths and verify word positions')
    workloads.add_argument('--text-repeat', dest='workload', action='store_const', const='text-repeat',
                           help='repeat identical connected text writes with checked layout reads')
    workloads.add_argument('--text-reflow', dest='workload', action='store_const', const='text-reflow',
                           help='alternate equal-length final lines and check every layout width')
    workloads.add_argument('--row-reflow', dest='workload', action='store_const', const='row-reflow',
                           help='time construction, first layout and checked edits of the first and last rows separately')
    workloads.add_argument('--offset-sizes', dest='workload', action='store_const', const='offset-sizes',
                           help='read a nested border box size across ancestor width changes')
    workloads.add_argument('--layout-reads', dest='workload', action='store_const', const='layout-reads',
                           help='read live style and geometry repeatedly between parent width changes')
    workloads.add_argument('--scroll-reads', dest='workload', action='store_const', const='scroll-reads',
                           help='read the last scroll box repeatedly, then change its offset and insert a sibling')
    workloads.add_argument('--scroll-writes', dest='workload', action='store_const', const='scroll-writes',
                           help='move one scroll box among many siblings and check every offset')
    workloads.add_argument('--scroll-pairs', dest='workload', action='store_const', const='scroll-pairs',
                           help='alternate writes to two scroll boxes and read both offsets')
    workloads.add_argument('--dirty-deep', dest='workload', action='store_const', const='dirty-deep',
                           help='edit two deep branches before reading all three heights')
    workloads.add_argument('--dirty-shallow', dest='workload', action='store_const', const='dirty-shallow',
                           help='repeat the dirty branch check near the root')
    workloads.add_argument('--id-queries', dest='workload', action='store_const', const='id-queries',
                           help='check document ID hits and misses while unrelated duplicate IDs change')
    workloads.add_argument('--scoped-ids', dest='workload', action='store_const', const='scoped-ids',
                           help='check element ID hits and misses while unrelated duplicate IDs change')
    workloads.add_argument('--duplicate-ids', dest='workload', action='store_const', const='duplicate-ids',
                           help='check scoped duplicate order while unrelated IDs change')
    workloads.add_argument('--scoped-controls', dest='workload', action='store_const', const='scoped-controls',
                           help='query nested form controls while unrelated duplicate IDs change')
    workloads.add_argument('--scoped-controls-clean', dest='workload', action='store_const', const='scoped-controls-clean',
                           help='query the same nested form controls without changing IDs')
    workloads.add_argument('--direct-deep', dest='workload', action='store_const', const='direct-deep',
                           help='check direct-child class and tag queries over 32 deep branches')
    workloads.add_argument('--direct-wide', dest='workload', action='store_const', const='direct-wide',
                           help='check the same direct-child queries with all descendants flattened')
    workloads.add_argument('--connect-subtree', dest='workload', action='store_const', const='connect-subtree',
                           help='attach a detached tree with 16,384 leaves in one operation')
    workloads.add_argument('--connect-replace', dest='workload', action='store_const', const='connect-replace',
                           help='attach the same tree with replaceChildren instead of appendChild')
    workloads.add_argument('--connect-policy', dest='workload', action='store_const', const='connect-policy',
                           help='attach the same subtree under a 64-source image policy header')
    for key in ('order-cluster', 'order-distant', 'order-edges'):
        workloads.add_argument('--' + key, dest='workload', action='store_const', const=key)
    workloads.add_argument('--sibling-order', dest='workload', action='store_const', const='sibling-order',
                           help='compare siblings in a deep tree and verify order after moving one')
    workloads.add_argument('--receiver-pairs', dest='workload', action='store_const', const='receiver-pairs',
                           help='alternate nodeType reads between a Text and a Comment')
    workloads.add_argument('--receiver-pool', dest='workload', action='store_const', const='receiver-pool',
                           help='check firstChild identity on a large pool of distinct parents')
    workloads.add_argument('--child-counts', dest='workload', action='store_const', const='child-counts',
                           help='check childElementCount across alternating element and comment edits')
    workloads.add_argument('--named-spans', dest='workload', action='store_const', const='named-spans',
                           help='retain a detached tree of named spans through the memory sample')
    workloads.add_argument('--animation-replacement', dest='workload', action='store_const', const='animation-replacement',
                           help='time replacement through the next frame and check persisted and surviving effects')
    workloads.add_argument('--animation-samples', dest='workload', action='store_const', const='animation-samples',
                           help='seek a paused effect and read interpolated opacity at every midpoint')
    workloads.add_argument('--animation-sparse', dest='workload', action='store_const', const='animation-sparse',
                           help='check two sparse margin tracks alongside dense opacity keyframes')
    workloads.add_argument('--animation-steps', dest='workload', action='store_const', const='animation-steps',
                           help='check the clock and opacity within and across easing steps')
    workloads.add_argument('--animation-cancels', dest='workload', action='store_const', const='animation-cancels',
                           help='cancel paused animations with no event listeners and check the idle state')
    workloads.add_argument('--animation-seeks', dest='workload', action='store_const', const='animation-seeks',
                           help='seek targetless animations and verify playback and effect time')
    workloads.add_argument('--scroll-offsets', dest='workload', action='store_const', const='scroll-offsets',
                           help='move an element scrollport and verify both coordinates after every move')
    workloads.add_argument('--frame-size', dest='workload', action='store_const', const='frame-size',
                           help='read a retained iframe VisualViewport across parent resizes')
    workloads.add_argument('--frame-count', dest='workload', action='store_const', const='frame-count',
                           help='read window.length 100,000 times with 16 blank frames and validate removal')
    workloads.add_argument('--images', dest='workload', action='store_const', const='images',
                           help='measure detached Image construction and validate dimensions without loading a src')
    workloads.add_argument('--srcset', dest='workload', action='store_const', const='srcset',
                           help='measure detached image srcset selection through asynchronous decode')
    workloads.add_argument('--srcset-short', dest='workload', action='store_const', const='srcset-short',
                           help='run the same decode workload with only 1x, 2x, 3x and duplicate 1x')
    workloads.add_argument('--detached', dest='workload', action='store_const', const='detached',
                           help='read a detached image size after unrelated layout changes')
    parser.set_defaults(workload='rows')
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument('--engines', nargs='+', choices=['chromium', 'webkit', 'firefox', 'ladybird', 'blood'],
                         default=['chromium'])
    targets.add_argument('--baseline', help='compare with another RV8 binary in ten alternating pairs')
    parser.add_argument('--cached-import-batches', type=int, default=1,
                        help='repeat --cached-imports batches in one session after one warmup '
                             '(default: 1); report total times and final RSS')
    args = parser.parse_args()
    if args.cached_import_batches < 1:
        parser.error('--cached-import-batches must be positive')
    if args.cached_import_batches != 1 and args.workload != 'cached-imports':
        parser.error('--cached-import-batches requires --cached-imports')
    if args.baseline and filecmp.cmp(args.binary, args.baseline, shallow=False):
        print('Warning: identical renderer binaries. These pairs measure noise, not a change.')
    print('RV8:', args.binary)
    with ExitStack() as stack:
        url, font_requests = URL, None
        if args.workload in ('frames', 'frame-size', 'font-demand', 'module-blockers', 'connect-policy') or args.workload.startswith('idb-'):
            url, font_requests = stack.enter_context(frame_server(policy=args.workload == 'connect-policy'))
        runners = {'RV8': lambda: rv8(args.binary, url)}
        if args.baseline:
            print('Baseline:', args.baseline)
            runners['Baseline'] = lambda: rv8(args.baseline, url)
            compare(runners, args.workload, 10, args.cached_import_batches, font_requests)
        else:
            if any(name != 'ladybird' for name in args.engines):
                from playwright.sync_api import sync_playwright
                driver = stack.enter_context(sync_playwright())
            for name in args.engines:
                if name == 'ladybird':
                    runners[name] = partial(ladybird, url)
                elif name == 'blood':
                    binary = shutil.which('blood-browser')
                    if not binary:
                        parser.error('--engines blood requires blood-browser on PATH')
                    # CDP advertises a Chromium compatibility version, not the release.
                    binary = os.path.abspath(binary)
                    print(subprocess.check_output([binary, '--version'], env={}, text=True).strip())
                    runners[name] = partial(reference, driver.chromium, url, blood=binary)
                else:
                    runners[name] = partial(reference, getattr(driver, name), url)
            compare(runners, args.workload, 5, args.cached_import_batches, font_requests)
