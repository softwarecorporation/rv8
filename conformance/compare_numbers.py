"""Compare numeric DOM returns: BASELINE CANDIDATE, or replay one saved JSONL file.
Use chromium, webkit or firefox instead of a candidate renderer for page-only comparison.
"""

import argparse
import hashlib
import json
import math
import os
import re
import signal
import sys
from contextlib import nullcontext
from statistics import median

from compare import URL, rv8


ORDERS = ('AB', 'BA', 'BA', 'AB') * 3
REFERENCES = {'chromium': 'C', 'webkit': 'W', 'firefox': 'F'}
CASES = {'nodeType': 'd.nodeType===1', 'childElementCount': 'd.childElementCount===128',
         'isConnected': 'd.isConnected===true', 'detached': 'x.isConnected===false',
         'length': 'x.length===17'}
READS = 524288
GATE = r'''(()=>{
    const d=document.createElement('div'), t=document.createTextNode('a🚀'), c=document.createElement('i');
    const get=Object.getOwnPropertyDescriptor(Node.prototype,'nodeType').get;
    let invalid=0;
    for(const o of [{},Object.create(d),new Proxy(d,{})]){
        try {get.call(o)} catch(e) {if(e instanceof TypeError) invalid++}
    }
    const checks=[invalid===3,typeof d.nodeType==='number',typeof d.isConnected==='boolean',
        d.isConnected===false,d.childElementCount===0,t.length===3,get.call(t)===3,
        get.call(document)===9,document.createElement('select').selectedIndex===-1];
    d.appendChild(t); document.body.appendChild(d);
    for(let i=0;i<48;i++){
        d.appendChild(c);
        if(d.childElementCount!==1||c.isConnected!==true||d.firstChild!==t) throw Error('append');
        c.remove();
        if(d.childElementCount!==0||c.isConnected!==false||t.parentNode!==d) throw Error('remove');
    }
    d.remove(); checks.push(t.isConnected===false);
    checks.push(new KeyboardEvent('x',{location:4294967295}).location===4294967295,
                new WheelEvent('x',{deltaMode:2147483648}).deltaMode===2147483648);
    for(const x of [0,-0,1,-1,2147483647,-2147483648,2147483648,4294967295,0.5,Number.MIN_VALUE,Infinity,-Infinity,NaN]){
        const p=new DOMPoint(x); checks.push(typeof p.x==='number'&&Object.is(p.x,x));
    }
    return JSON.stringify(checks);
})()'''
SETUP = '''(()=>{
    const d=document.body.appendChild(document.createElement('div')), x=document.createTextNode('abcdefghijklmnopq');
    for(let i=0;i<128;i++) d.appendChild(document.createElement('i'));
    function read(n){
        let hits=0; const t=performance.now();
        for(let i=0;i<n;i++) hits+=EXPR;
        const ms=performance.now()-t;
        if(hits!==n||d.nodeType!==1||d.childElementCount!==128||!d.isConnected||x.isConnected||x.length!==17)
            throw Error('bad '+hits);
        return JSON.stringify([hits,ms]);
    }
    window.batch=read; return read(16384);
})()'''


def gate(evaluate):
    checks = json.loads(evaluate(GATE))
    if len(checks) != 25 or not all(v is True for v in checks):
        raise ValueError(f'number controls failed: {checks}')


def worlds(page, navigate):
    def host(js):
        return page.func('EvaluateInHostWorld', js)

    def check(call, expr):
        if call(f'String({expr})') != 'true':
            raise ValueError(f'world check failed: {expr}')

    for i in range(2):
        if i:
            navigate(URL + '<p>new</p>')
        for call in (page, host):
            check(call, "typeof window.numbersWorld==='undefined'")
        page("window.numbersWorld='page';window.numberNode=document.body.appendChild(document.createElement('section'));'ok'")
        check(host, "typeof window.numbersWorld==='undefined'")
        host("window.numbersWorld='host';window.numberNode=document.querySelector('section');"
             "window.numberNode.appendChild(document.createElement('i'));'ok'")
        for call, name in ((page, 'page'), (host, 'host'), (page, 'page')):
            check(call, f"window.numbersWorld==='{name}'&&window.numberNode===document.querySelector('section')"
                        '&&window.numberNode.childElementCount===1&&window.numberNode.isConnected===true'
                        '&&window.numberNode.nodeType===1')
            gate(call)
        page("window.numberNode.remove();'ok'")
        check(host, 'window.numberNode.isConnected===false')


def schedule():
    for i, order in enumerate(ORDERS):
        for side in order:
            yield i, order, side, list(CASES)[::-1 if i % 2 else 1]


def measure(evaluate, keys):
    samples = {}
    for key in keys:
        warm = evaluate(SETUP.replace('EXPR', CASES[key]))
        samples[key] = [json.loads(warm)] + [json.loads(evaluate(f'batch({READS})')) for _ in range(4)]
    return samples


def run(binaries):
    reference = binaries['B'] in REFERENCES
    versions = {}
    for side, path in binaries.items():
        if side == 'B' and reference:
            continue
        with open(path, 'rb') as f:
            versions[side] = hashlib.file_digest(f, 'sha256').hexdigest()
    if versions['A'] == versions.get('B'):
        raise ValueError('choose different renderer builds')
    if reference:
        from compare_callbacks import session, sync_playwright

    def timeout(*_):
        raise TimeoutError('getter session timed out')

    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() if reference else nullcontext() as driver:
        for i, order, side, keys in schedule():
            engine = binaries[side] if reference and side == 'B' else 'rv8'
            signal.alarm(90)
            try:
                if engine == 'rv8':
                    with rv8(binaries[side]) as (_, evaluate, navigate):
                        worlds(evaluate, navigate)
                        samples = measure(evaluate, keys)
                else:
                    with session(driver, REFERENCES[engine], {}) as (evaluate, version, _):
                        versions[side] = version
                        gate(evaluate)
                        samples = measure(evaluate, keys)
            finally:
                signal.alarm(0)
            yield dict(i=i, order=order, side=side, engine=engine, version=versions[side],
                       controls=150 if engine == 'rv8' else 25, load=os.getloadavg()[0], samples=samples)


def report(rows):
    versions, loads = {}, []
    unresolved = set()
    pairs = [{} for _ in ORDERS]
    for (i, order, side, keys), row in zip(schedule(), rows, strict=True):
        engine, version = row['engine'], row['version']
        load, samples = row['load'], row['samples']
        if (type(row['i']) is not int or (row['i'], row['order'], row['side']) != (i, order, side)
                or not isinstance(version, str) or not version.strip()
                or versions.setdefault(side, (engine, version)) != (engine, version)
                or (not re.fullmatch('[0-9a-f]{64}', version) if engine == 'rv8'
                    else side != 'B' or engine not in REFERENCES)
                or row['controls'] != (150 if engine == 'rv8' else 25)
                or type(load) not in (int, float) or not 0 <= load < math.inf or list(samples) != keys):
            raise ValueError(f'invalid session {i} {side}')
        loads.append(load)
        data = pairs[i][side] = {}
        for key, batches in samples.items():
            for j, ((hits, ms), n) in enumerate(zip(batches, [16384] + [READS]*4, strict=True)):
                if (type(hits) is not int or hits != n or type(ms) not in (int, float)
                        or not 0 <= ms < math.inf):
                    raise ValueError(f'invalid batch {i} {side} {key} {j}')
                if j >= 2 and not ms:
                    if engine not in ('webkit', 'firefox'):
                        raise ValueError(f'zero time {i} {side} {key} {j}')
                    unresolved.add(key)
            data[key] = median(ms for _, ms in batches[2:]) * 1e6 / READS
    if versions['A'] == versions['B']:
        raise ValueError('identical renderer builds')

    def span(xs):
        return f'{median(xs):.4f}[{min(xs):.4f},{max(xs):.4f}]'

    print('ns/read, 3-batch session median; load', span(loads), file=sys.stderr)
    print('case A B paired_pct AB_pct BA_pct wins losses', file=sys.stderr)
    for key in CASES:
        if key in unresolved:
            print(key, 'below reference timer resolution', file=sys.stderr)
            continue
        a, b = [[pair[s][key] for pair in pairs] for s in 'AB']
        delta = [100*(y/x-1) for x, y in zip(a, b)]
        split = [round(median(d for d, o in zip(delta, ORDERS) if o == order), 3) for order in ('AB', 'BA')]
        print(key, span(a), span(b), span(delta), *split, sum(d < 0 for d in delta),
              sum(d > 0 for d in delta), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate', nargs='?')
    args = parser.parse_args()
    if not args.candidate:
        with open(args.baseline) as f:
            return report(map(json.loads, f))

    def capture():
        for row in run({'A': args.baseline, 'B': args.candidate}):
            print(json.dumps(row, allow_nan=False), flush=True)
            yield row

    report(capture())


if __name__ == '__main__':
    main()
