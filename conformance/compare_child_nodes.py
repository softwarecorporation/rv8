"""Measure live childNodes reads during tail edits in two RV8 builds and Chromium."""

import argparse
import filecmp
import itertools
import json
import math
import signal
import sys
import time
from statistics import median

from playwright.sync_api import sync_playwright

from compare_callbacks import session, stats, timeout
from compare_overwrites import renderer_rss


REPLAY = r'''(() => {
    const a=document.createElement('div'), b=document.createElement('div'), list=a.childNodes;
    const ids=new Map(), out=[];
    function id(n) { if(!ids.has(n)) ids.set(n,ids.size+1); return ids.get(n); }
    function check(tag) {
        const expected=[];
        for(let n=a.firstChild;n;n=n.nextSibling) expected.push(n);
        const got=Array.from(list), it=list.values();
        if(list!==a.childNodes || list.length!==expected.length || got.length!==expected.length ||
           list[expected.length]!==undefined || list.item(expected.length)!==null) throw Error('bounds '+tag);
        for(let i=0;i<expected.length;i++) {
            if(expected[i]!==list[i] || list.item(i)!==expected[i] || got[i]!==expected[i] ||
               it.next().value!==expected[i]) throw Error('identity '+tag+' '+i);
        }
        if(!it.next().done) throw Error('done');
        out.push([tag,expected.map(id)]);
    }
    a.innerHTML='<b></b>text<!--C-->'.repeat(13); check('mixed');
    const snap=a.querySelectorAll('b'), old=Array.from(snap), iter=list.values();
    if(iter.next().value!==a.firstChild) throw Error('start');
    a.removeChild(a.lastChild); a.appendChild(document.createTextNode('new')); check('churn');
    const remain=Array.from(iter);
    if(remain.length!==list.length-1 || remain.some((n,i)=>n!==list[i+1])) throw Error('mid iteration');
    for(let i=0;i<18;i++) { b.appendChild(a.lastChild); check('move'+i); }
    a.appendChild(b.firstChild); check('return');
    a.replaceChild(document.createDocumentFragment(),a.lastChild); check('empty fragment');
    const f=document.createDocumentFragment();
    f.appendChild(document.createElement('u')); f.appendChild(document.createComment('x'));
    a.replaceChild(f,a.lastChild); check('fragment');
    a.replaceChild(a.firstChild,a.lastChild); check('move first');
    a.replaceChild(a.lastChild,a.lastChild.previousSibling); check('move last');
    a.insertBefore(a.lastChild,a.firstChild); check('prepend'); a.removeChild(list[4]); check('middle');
    while(a.firstChild) { a.removeChild(a.lastChild); check('drain'); }
    a.innerHTML='<i></i>'.repeat(40); list.item(14); a.lastChild.remove(); check('partial');
    a.textContent=''; check('clear'); a.appendChild(document.createComment('again')); check('refill');
    if(snap.length!==old.length || old.some((n,i)=>snap[i]!==n)) throw Error('snapshot');
    return JSON.stringify(out);
})()'''
BENCH = r'''((size, rounds, mode, local) => {
    const a=document.createElement('div'), b=document.createElement('div');
    a.innerHTML=b.innerHTML='<i></i>'.repeat(size);
    const list=a.childNodes, pivot=size>>1, mid=list.item(pivot), first=a.firstChild;
    const parent=local?a:b, tail=document.createTextNode('tail'), changed=parent.childNodes;
    let sum=0;
    const start=performance.now();
    for(let i=0;i<rounds;i++) {
        parent.appendChild(tail);
        if(list.length!==size+Number(local) || changed[size]!==tail) throw Error('append');
        parent.removeChild(tail);
        if(list.length!==size) throw Error('remove');
        if(mode==='iter') {
            let j=0;
            for(const node of list) {
                if(j===pivot) { if(node!==mid) throw Error('iterator'); break; }
                j++;
            }
            if(j!==pivot) throw Error('early end');
            sum+=j;
        } else {
            const index=mode==='first'?0:pivot;
            if((i%2?list.item(index):list[index])!==(index?mid:first)) throw Error('index');
            sum+=index+1;
        }
    }
    return JSON.stringify([performance.now()-start,sum]);
})'''
CASES = [(128, 1500, 'middle'), (2048, 1500, 'first'), (2048, 1500, 'middle'), (2048, 40, 'iter')]


def sample(evaluate, get_pid):
    pid = get_pid()
    time.sleep(0.25)
    before = renderer_rss(pid)
    states = json.loads(evaluate(REPLAY))
    if len(states) != 49:
        raise ValueError('incomplete mutation replay')
    timings = {}
    for n, count, mode in CASES:
        expected = count * {'first': 1, 'middle': n//2 + 1, 'iter': n//2}[mode]
        pair = timings[f'{n}/{count}/{mode}'] = [[], []]
        for i in range(8):
            for local in ((0, 1) if i % 2 else (1, 0)):
                ms, total = json.loads(evaluate(f'{BENCH}({n},{count},"{mode}",{local})'))
                if total != expected or not math.isfinite(ms) or ms < 0:
                    raise ValueError(f'{mode}: invalid result {ms}, {total}')
                if i:
                    pair[local].append(ms)
    time.sleep(0.25)
    after = renderer_rss(pid)
    time.sleep(0.75)
    settled = renderer_rss(pid)
    if get_pid() != pid:
        raise RuntimeError('renderer changed during run')
    return dict(pid=pid, states=states, ms=timings, before=before, after=after, settled=settled)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    args = parser.parse_args()
    if filecmp.cmp(args.baseline, args.candidate, shallow=False):
        parser.error('choose different renderer builds')
    binaries = {'A': args.baseline, 'B': args.candidate}
    orders = list(itertools.permutations('ABC'))
    pairs = []
    signal.signal(signal.SIGALRM, timeout)
    with sync_playwright() as driver:
        for i in range(12):
            order = orders[(i + i//6*3) % 6]
            states, pair = {}, {}
            for side in order:
                signal.alarm(90)
                try:
                    with session(driver, side, binaries) as (evaluate, version, get_pid):
                        row = sample(evaluate, get_pid)
                finally:
                    signal.alarm(0)
                print(json.dumps(dict(round=i, order=''.join(order), side=side, version=version,
                                      **row), allow_nan=False), flush=True)
                states[side] = row['states']
                result = pair[side] = {}
                for key, (control, local) in row['ms'].items():
                    result[key+'/control'] = median(control)
                    result[key+'/local'] = median(local)
                    result[key+'/penalty'] = median(local) - median(control)
                result['growth MiB'] = row['settled'] - row['before']
            if not states['A'] == states['B'] == states['C']:
                raise ValueError(f'mutation replay differs in round {i}')
            pairs.append(pair)
    print('case', args.baseline, args.candidate, 'Chromium', 'paired B-A', 'B lower', sep='\t', file=sys.stderr)
    for key in pairs[0]['A']:
        a, b, c = [[p[side][key] for p in pairs] for side in 'ABC']
        delta = [y-x for x, y in zip(a, b)]
        print(key, stats(a), stats(b), stats(c), stats(delta), sum(d < 0 for d in delta),
              sep='\t', file=sys.stderr)


if __name__ == '__main__':
    main()
