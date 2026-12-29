"""Compare anchor.origin in two macOS arm64 RV8 builds and Chromium.

Supply BASELINE CANDIDATE to emit JSON lines, or one JSONL file to replay.
The summary goes to stderr. Only live runs require Playwright.
"""

import argparse
import hashlib
import itertools
import json
import math
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

CASES = ['ordinary', 'blob', 'credential', 'mixed', 'first']
ORDERS = [''.join(p) for p in itertools.permutations('ABC')] * 2

# Preserve the original work.js setup, including the URL sets retained during RSS sampling.
PAGE = r'''((chromium=false) => {
  let checks = 0;
  function eq(actual, expected, label) {
    if (actual !== expected) throw Error(`${label}: ${actual} != ${expected}`);
    checks++;
  }
  const base = document.head.appendChild(document.createElement('base'));
  const second = document.implementation.createHTMLDocument('other');
  second.head.appendChild(second.createElement('base')).href = 'http://other.test:8888/c/';
  for (const tag of ['a','area','link']) {
    const el = document.createElement(tag);
    function expect(href, origin='', path='') {
      for (let i=0; i<3; i++) {
        eq(el.href, href, tag+'.href');
        eq(el.origin, tag==='link'?undefined:origin, tag+'.origin');
        eq(el.pathname, tag==='link'?undefined:path, tag+'.pathname');
      }
    }
    base.href='https://first.test/a/';
    expect('');
    el.href='p q';
    expect('https://first.test/a/p%20q','https://first.test','/a/p%20q');
    base.href='https://next.test/b/';
    expect('https://next.test/b/p%20q','https://next.test','/b/p%20q');
    second.adoptNode(el);
    expect('http://other.test:8888/c/p%20q','http://other.test:8888','/c/p%20q');
    document.adoptNode(el);
    expect('https://next.test/b/p%20q','https://next.test','/b/p%20q');
    el.setAttribute('href','http://[bad');
    expect('http://[bad');
    el.getAttributeNode('href').value='https://u:p@[::1]:443/x';
    expect('https://u:p@[::1]/x','https://[::1]','/x');
    if (tag!=='link') {
      el.host='foo.test:9090';
      expect('https://u:p@foo.test:9090/x','https://foo.test:9090','/x');
      el.pathname='/changed';
      expect('https://u:p@foo.test:9090/changed','https://foo.test:9090','/changed');
    }
    el.href='blob:https://inner.test/id';
    expect(el.getAttribute('href'),'https://inner.test','https://inner.test/id');
    base.href='http://changed.test/';
    expect('blob:https://inner.test/id','https://inner.test','https://inner.test/id');
    el.href='data:text/plain,hi';
    expect('data:text/plain,hi','null','text/plain,hi');
    el.href='';
    expect('http://changed.test/','http://changed.test','/');
    el.removeAttribute('href');
    expect('');
  }
  for (const tag of ['a','area']) {
    const e=document.createElement(tag);
    for (const [input,origin] of [
      ['HTTP://EXAMPLE.TEST:80/?x=@#f','http://example.test'],
      ['https://bücher.test:443/a','https://xn--bcher-kva.test'],
      ['https://[2001:0db8:0:0::1]:8443/a','https://[2001:db8::1]:8443'],
      ['ftp://example.test:21/a','ftp://example.test'],
      ['ws://example.test:80','ws://example.test'],
      ['wss://example.test:443','wss://example.test'],
      ['http://127.1:0/a','http://127.0.0.1:0'],
      ['https://example.test:65535/a','https://example.test:65535'],
      ['https://example.test:65536/a',''],
      ['https://u@example.test:444/a','https://example.test:444'],
      ['https://:p@example.test/a','https://example.test'],
      ['https://u%40:p@[::1]:444/a','https://[::1]:444'],
      ['https://@example.test/a','https://example.test'],
      ['custom://example.test:42/a','null'],['file:///tmp/a',chromium?'file://':'null'],
      ['mailto:hello@example.test','null'],['blob:ftp://example.test/id',chromium?'ftp://example.test':'null'],
      ['blob:https://example.test:443/id','https://example.test'],['http://[','']
    ]) {
      e.href=input;
      for(let i=0;i<3;i++) eq(e.origin,origin,tag+':'+input);
      if (/^(ftp|https?|wss?):$/.test(e.protocol) && origin && !e.username && !e.password) {
        eq(e.href.slice(0,e.href.indexOf('/',e.protocol.length+2)),origin,'canonical prefix '+input);
      }
    }
  }
  const cases=[];
  for (const kind of ['relative','blob','invalid']) {
    const urls=Array.from({length:64},(_,i)=>kind==='blob'?`blob:https://h${i}.test:8443/id-${i}`:
      kind==='invalid'?`http://[bad${i}`:`//h${i}.test:8443/d${i}/../a%20b/${i}?q=${i}#f`);
    for(const tag of ['a','link']) {
      const els=urls.map(s=>{const e=document.createElement(tag); e.href=s; return e});
      for(const prop of tag==='a'?['href','origin','pathname']:['href']) {
        const expected=urls.map(s=>kind==='invalid'?(prop==='href'?s:''):new URL(s,base.href)[prop]);
        els.forEach((e,i)=>eq(e[prop],expected[i],kind+prop));
        for(const size of tag==='link'?[1,64]:[64]) {
          const sum=expected.slice(0,size).reduce((n,s)=>n+s.length,0)*(32768/size);
          cases.push([`${kind}.${tag}.${prop}.${size}`,()=>{
            let n=0;
            const start=performance.now();
            for(let i=0;i<32768;i++) n+=els[i&(size-1)][prop].length;
            const elapsed=performance.now()-start;
            eq(n,sum,kind+prop); return elapsed;
          }]);
        }
      }
    }
  }
  window.runUrls=round=>Object.fromEntries(cases.map((_,i)=>{
    const [name,run]=cases[(i*7+round*4)%cases.length]; return [name,run()];
  }));
  return checks+' checks passed';
})
'''.strip()
TEST = r'''((kind, n, seed) => {
  const size = kind === 'first' ? n : 64;
  const nodes = [], expected = [];
  for (let j=0; j<size; j++) {
    const host = `h${j}.test`;
    let input = `//${host}:8443/d${j}/../a%20b/${j}?q=${j}#f`;
    let want = `http://${host}:8443`; // final base in work.js
    if (kind === 'blob') {
      input = `blob:https://${host}:8443/id-${j}`;
      want = `https://${host}:8443`;
    } else if (kind === 'credential') {
      input = `https://${j%2?'u'+j:''}:p%40${j}@${host}:8443/p`;
      want = `https://${host}:8443`;
    } else if (kind === 'mixed') {
      const [scheme,standard] = [['ftp',21],['ws',80],['wss',443],['http',80],['https',443]][j%5];
      const port = [standard,0,8100+j,65535][j%4];
      const [raw,ascii] = j%3===0 ? [`bücher.${host}`,`xn--bcher-kva.${host}`] :
        j%3===1 ? [`[2001:0db8::${j}]`,`[2001:db8::${j}]`] : [host,host];
      input = `${scheme}://${raw}:${port}/p?x=@#${j}`;
      want = `${scheme}://${ascii}`+(port===standard?'':':'+port);
    }
    const a = document.createElement('a');
    a.setAttribute('href',input);
    nodes.push(a);
    expected.push(want);
  }
  if (kind !== 'first') {
    for(let j=0;j<size;j++) if(nodes[j].origin!==expected[j]) throw Error('prime '+kind+j);
  }
  // Keep the same live sets through the settled RSS sample for every case order.
  (window.originSets ??= {})[kind] = nodes;
  let checked=0, sum=0;
  const start=performance.now();
  for(let i=0;i<n;i++) {
    const j=(i*37+seed)&(size-1); // odd stride visits every first-read node exactly once
    const value=nodes[j].origin;
    if(value!==expected[j]) throw Error(`${kind}[${j}]: ${value} != ${expected[j]}`);
    sum+=value.charCodeAt((i+seed+(i>>>6))%value.length);
    checked++;
  }
  const ms=performance.now()-start;
  return JSON.stringify({ms,checked,sum,size});
})
'''


def schedule(orders):
    for i, order in enumerate(orders):
        k = i % 5
        keys = CASES[k:] + CASES[:k]
        for side in order:
            yield i, order, side, keys[::-1] if i >= 6 else keys


def rss(pid):
    return int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(pid)]))


def measure(binaries, orders):
    from playwright.sync_api import sync_playwright
    from compare_callbacks import session, timeout

    if (sys.platform, platform.machine()) != ('darwin', 'arm64'):
        raise ValueError('requires native macOS arm64')
    hashes = {s: hashlib.sha256(Path(p).read_bytes()).hexdigest() for s, p in binaries.items()}
    if hashes['A'] == hashes['B']:
        raise ValueError('identical binaries')
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i, order, side, keys in schedule(orders):
            signal.alarm(90)
            try:
                with session(driver, side, binaries) as (ev, version, get_pid):
                    pid = get_pid()
                    if not pid or ev(f'{PAGE}({json.dumps(side=="C")})') != '1260 checks passed':
                        raise ValueError('missing renderer or failed controls')
                    ev('window.testOrigins=' + TEST + '; "ready"')

                    def run(key, n):
                        return json.loads(ev(f'testOrigins("{key}",{n},{i*13+7})'))

                    warm = {key: run(key, 4096) for key in keys}
                    time.sleep(0.25)
                    before = rss(pid)
                    samples = {key: run(key, 32768 if key == 'first' else 131072) for key in keys}
                    time.sleep(0.25)
                    after = rss(pid)
                    time.sleep(0.75)
                    settled = rss(pid)
                    if get_pid() != pid:
                        raise ValueError('renderer changed')
                row = dict(
                    i=i,
                    order=order,
                    side=side,
                    pid=pid,
                    version=hashes.get(side, version),
                    controls=1260,
                    warm=warm,
                    samples=samples,
                    before=before,
                    after=after,
                    settled=settled,
                )
            finally:
                signal.alarm(0)
            yield row


def report(rows, orders):
    pairs = [{} for _ in orders]
    pids, versions, sums = set(), {}, {}
    for row, (i, order, side, keys) in zip(rows, schedule(orders), strict=True):
        pid, v = row['pid'], row['version']
        if (
            (row['i'], row['order'], row['side']) != (i, order, side)
            or row['controls'] != 1260
            or type(pid) != int
            or pid <= 0
            or pid in pids
            or not v
            or versions.setdefault(side, v) != v
        ):
            raise ValueError('invalid session')
        pids.add(pid)
        data = pairs[i][side] = {}
        for batch in ('warm', 'samples'):
            if list(row[batch]) != keys:
                raise ValueError('wrong workload order')
            for key, r in row[batch].items():
                n = 4096 if batch == 'warm' else 32768 if key == 'first' else 131072
                if (
                    r['checked'] != n
                    or r['size'] != (n if key == 'first' else 64)
                    or not 0 < r['ms'] < math.inf
                    or not 0 < r['sum'] <= 127 * n
                    or sums.setdefault((i, batch, key), r['sum']) != r['sum']
                ):
                    raise ValueError(f'bad {side} round {i} {key}: {r}')
                if batch == 'samples':
                    data[key] = r['ms'] * 1e6 / n
        for key in ('before', 'after', 'settled'):
            if type(row[key]) != int or row[key] <= 0:
                raise ValueError('invalid RSS')
            data[key] = row[key]
        data['growth'] = data['settled'] - data['before']
    if versions['A'] == versions['B']:
        raise ValueError('identical versions')
    if len(orders) == 1:
        print('Smoke only: all three sessions passed.', file=sys.stderr)
        return

    def span(x):
        return f'{median(x):.3f}[{min(x):.3f},{max(x):.3f}]'

    print(versions, file=sys.stderr)
    print('metric unit A B C paired_change AB BA B_lower', file=sys.stderr)
    for key in CASES + ['before', 'after', 'settled', 'growth']:
        a, b, c = [[pair[s][key] for pair in pairs] for s in 'ABC']
        delta = [100 * (y / x - 1) if key in CASES else y - x for x, y in zip(a, b)]
        split = [median(d for d, o in zip(delta, orders) if o.replace('C', '') == ab) for ab in ('AB', 'BA')]
        print(
            key,
            'ns/read,%' if key in CASES else 'KiB',
            *map(span, (a, b, c, delta)),
            *map(lambda x: round(x, 3), split),
            sum(d < 0 for d in delta),
            file=sys.stderr,
        )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='baseline renderer or JSONL replay file')
    parser.add_argument('candidate', nargs='?')
    parser.add_argument(
        '--smoke', action='store_true', help='run or replay one ABC round without a comparison'
    )
    args = parser.parse_args()
    orders = ORDERS[:1] if args.smoke else ORDERS
    if args.candidate:
        rows = []
        for row in measure({'A': args.baseline, 'B': args.candidate}, orders):
            print(json.dumps(row, allow_nan=False), flush=True)
            rows.append(row)
    else:
        rows = [json.loads(line) for line in Path(args.baseline).read_text().splitlines()]
    report(rows, orders)
