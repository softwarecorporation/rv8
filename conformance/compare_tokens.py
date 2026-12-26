"""DOMTokenList: run controls with one renderer, compare two, or --replay a JSONL file."""

import argparse
import filecmp
import json
import math
import sys
from contextlib import nullcontext, redirect_stdout
from statistics import median

from compare import reference, rv8


ORDERS = ('AB', 'BA', 'BA', 'AB') * 2
CASES = [f'{size}:{mode}' for size in (6, 8, 9, 64)
         for mode in ('first', 'last', 'miss', 'short', 'item')]
SCRIPT = r'''(()=>{
function controls(){
  let n=0;
  function eq(a,b,msg){if(a!==b)throw Error(msg+': '+JSON.stringify([a,b]));n++}
  const h='product-\ud800',l='product-\udc00',r='product-\ufffd',p=h+'\udc00';
  for(const el of [document.createElement('div'),document.createElementNS('http://www.w3.org/2000/svg','g')]){
    const t=el.classList;
    el.setAttributeNS('urn:test','x:class','hidden-token');
    function verify(a){
      eq(t.length,a.length,'length');
      for(let i=0;i<a.length;i++){
        eq(t.item(i),a[i],'order '+i);eq(t.contains(a[i]),true,'contains '+i);
      }
      eq(t.item(a.length),null,'end');eq(t.item(-1),null,'wrap');
      for(const s of [h,l,r,p,'product-\ud801','hidden-token','product-0000','product-0001','product-0255','café-card','cafÃ©-card','e\u0301-selected','é-selected','product-\0end','product-\0END','a b',''])
        eq(t.contains(s),a.includes(s),'query '+JSON.stringify(s));
      eq(el.getAttributeNS('urn:test','class'),'hidden-token','namespace');
    }
    const keys=Array.from({length:256},(_,i)=>'product-'+String(i).padStart(4,'0'));
    el.setAttribute('class',keys.join(' '));const attr=el.getAttributeNode('class');
    for(const size of [256,9,8,7,8,9,64]){
      const a=keys.slice(0,size);a.splice(2,5,r,p,'café-card','e\u0301-selected','product-\0end');
      attr.value=' '+a.join('\t')+'\f'+a[0]+'\r';verify(a);
      const snapshot=t.item(2);
      t.add(h,l,h);verify([...a,h,l]);
      t.remove(r,h);verify([...a.filter(s=>s!==r),l]);
      t.value=a.join(' ');verify(a);eq(snapshot,r,'snapshot');
    }
    t.value=keys.slice(0,8).join(' ');
    eq(t.contains({toString(){t.add('ninth-key');return 'ninth-key'}}),true,'8 to 9');
    eq(t.contains({toString(){t.remove('ninth-key');return 'ninth-key'}}),false,'9 to 8');
    eq(t.item({valueOf(){attr.value=h+' '+r;return 1}}),r,'index coercion');verify([h,r]);
    el.removeAttribute('class');attr.value='stale-attr';verify([]);
    el.setAttribute('class','fresh-token');verify(['fresh-token']);eq(t.contains('stale-attr'),false,'detached');
  }
  return n;
}
function measure(size,mode,n){
  const a=Array.from({length:size},(_,i)=>'product-card-'+String(i).padStart(3,'0'));
  a[1]='flex';const e=document.createElement('div');e.className=a.join(' ');
  const t=e.classList,last=size-1,query=mode==='first'?a[0]:mode==='short'?'flex':mode==='miss'?'product-card-999':a[last];
  if(t.length!==size||t.item(last)!==a[last]||t.contains(query)!==(mode!=='miss'))throw Error('setup');
  let ok=0;const start=performance.now();
  if(mode==='item'){for(let i=0;i<n;i++)ok+=t.item(last)===query}
  else {const expected=mode!=='miss';for(let i=0;i<n;i++)ok+=t.contains(query)===expected}
  return [performance.now()-start,ok];
}
window.measure=measure;
return String(controls());
})()'''


def schedule():
    for i, order in enumerate(ORDERS):
        offset = i * 7 % len(CASES)
        yield i, order, CASES[offset:] + CASES[:offset]


def valid_ms(ms, warm=False):
    return type(ms) in (int, float) and 0 <= ms < math.inf and (warm or ms > 0)


def sample(driver, binary, keys, calls):
    # compare.reference prints the browser version; reserve stdout for JSONL.
    engine = reference(driver.chromium) if binary == 'chromium' else rv8(binary)
    with redirect_stdout(sys.stderr), engine as (_, evaluate, _):
        if evaluate(SCRIPT) != '7168':
            raise ValueError(f'{binary}: expected 7168 token checks')
        times = {}
        for count in (min(calls, 4000), calls):
            for key in keys:
                size, mode = key.split(':')
                expr = f'JSON.stringify(measure({size},"{mode}",{count}))'
                ms, hits = json.loads(evaluate(expr))
                if type(hits) is not int or hits != count or not valid_ms(ms, count < calls):
                    raise ValueError(f'{binary} {key}: {hits}/{count} correct in {ms} ms')
                times[key] = ms
        return times


def report(rows, calls):
    pairs = []
    for row, (i, order, keys) in zip(rows, schedule(), strict=True):
        pair = row['ms']
        if (type(row['round']) is not int or row['round'] != i or row['order'] != order
                or type(row['calls']) is not int or row['calls'] != calls or list(pair) != list(order)):
            raise ValueError(f'invalid round {i}')
        for side, times in pair.items():
            if list(times) != keys or not all(map(valid_ms, times.values())):
                raise ValueError(f'invalid timings or case order in round {i} {side}')
        pairs.append(pair)

    def span(xs):
        return f'{median(xs):.3f}[{min(xs):.3f},{max(xs):.3f}]'

    print('case A_ms B_ms paired_pct AB_pct BA_pct B_wins', file=sys.stderr)
    for key in CASES:
        a, b = [[p[side][key] for p in pairs] for side in 'AB']
        delta = [100 * (y/x - 1) for x, y in zip(a, b)]
        split = [round(median(d for d, o in zip(delta, ORDERS) if o == order), 3) for order in ('AB', 'BA')]
        print(key, *map(span, (a, b, delta)), *split, sum(d < 0 for d in delta), file=sys.stderr)


def unique_fields(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError('duplicate JSON field')
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='renderer, chromium, or JSONL with --replay')
    parser.add_argument('candidate', nargs='?', help='second renderer or chromium')
    parser.add_argument('--calls', type=int, default=100000, help='calls per timed case (also checked on replay)')
    parser.add_argument('--replay', action='store_true')
    args = parser.parse_args()
    if args.calls <= 0:
        parser.error('calls must be positive')
    if args.replay:
        if args.candidate:
            parser.error('--replay takes one JSONL file')
        with open(args.baseline) as f:
            return report((json.loads(line, object_pairs_hook=unique_fields) for line in f), args.calls)

    binaries = {'A': args.baseline, 'B': args.candidate}
    use_browser = 'chromium' in binaries.values()
    if use_browser:
        from playwright.sync_api import sync_playwright
    if args.candidate and (args.baseline == args.candidate or
                           (not use_browser and filecmp.cmp(args.baseline, args.candidate, shallow=False))):
        parser.error('choose different engines')
    with sync_playwright() if use_browser else nullcontext() as driver:
        if not args.candidate:
            sample(driver, args.baseline, [], args.calls)
            print(args.baseline, 'checks', 7168)
            return
        rows = []
        for i, order, keys in schedule():
            pair = {s: sample(driver, binaries[s], keys, args.calls) for s in order}
            row = dict(round=i, order=order, calls=args.calls, ms=pair)
            print(json.dumps(row, allow_nan=False), flush=True)
            rows.append(row)
        report(rows, args.calls)


if __name__ == '__main__':
    main()
