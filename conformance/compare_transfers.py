"""Compare checked 32 × 1 MiB structuredClone batches in two RV8 releases and Playwright."""

import argparse
import ctypes
import filecmp
import json
import sys
import time
from contextlib import redirect_stdout

from playwright.sync_api import sync_playwright

from compare import reference, rv8


SETUP = '''(mode => {
  function check(condition) {
    if (!condition) throw Error('transfer check ' + (checks + 1));
    checks++;
  }
  function throws(fn, name) {
    try { fn(); } catch (e) { check(e.name === name); return; }
    throw Error('expected ' + name);
  }
  let checks = 0;
  const b = new ArrayBuffer(16, {maxByteLength: 32}), a = new Uint8Array(b, 4);
  a.set([11, 22, 33, 44]);
  const source = {a, b, f: new Uint8Array(b, 4, 4), d: new DataView(b, 4), h: new DataView(b, 4, 4)};
  source.self = source;
  source.map = new Map([[b, a], [a, source]]);
  const r = structuredClone(source, {transfer: [b]});
  check(b.detached && !a.length && r.b.resizable && r.b.maxByteLength === 32);
  check(r.self === r && r.map.get(r.b) === r.a && r.map.get(r.a) === r);
  check([r.a, r.f, r.d, r.h].every(v => v.buffer === r.b && v.byteOffset === 4));
  r.h.setUint8(0, 77);
  check(r.a[0] === 77 && r.f[0] === 77 && r.d.getUint8(0) === 77);
  r.b.resize(6);
  check(r.a.length === 2 && r.d.byteLength === 2 && !r.f.length && !r.f.byteOffset);
  throws(() => r.h.byteLength, 'TypeError');
  r.b.resize(24);
  check(r.a.length === 20 && r.d.byteLength === 20 && r.f.length === 4 && r.h.byteLength === 4);
  check(r.f.join() === '77,22,0,0' && r.h.getUint8(1) === 22);
  r.b.resize(3);
  check(!r.a.length && !r.f.length);
  throws(() => r.d.byteLength, 'TypeError');
  r.b.resize(32);
  check(r.a.length === 28 && r.f.length === 4 && !r.d.getUint8(0) && !r.h.getUint8(0));
  throws(() => r.b.resize(33), 'RangeError');
  r.a[0] = 99;
  const send = value => structuredClone(value, {transfer: [r.b]});
  throws(() => structuredClone(r, {transfer: [r.b, r.b]}), 'DataCloneError');
  throws(() => send({r, fn(){}}), 'DataCloneError');
  const marker = Error('getter');
  let caught;
  try { send({r, get bad(){ throw marker; }}); } catch (e) { caught = e; }
  check(caught === marker);
  check(!r.b.detached && r.a[0] === 99);
  r.b.resize(6);
  for (const view of [r.f, r.h]) {
    throws(() => send(view), 'DataCloneError');
    check(!r.b.detached && r.d.getUint8(0) === 99);
  }
  const t = send({b: r.b, a: r.a});
  check(r.b.detached && t.a.buffer === t.b && t.a.length === 2 && t.a[0] === 99);

  const move = mode !== 'rab-copy', rab = mode !== 'fixed-transfer';
  function make(n) {
    const b = rab ? new ArrayBuffer(n, {maxByteLength: n + 64}) : new ArrayBuffer(n);
    const a = new Uint8Array(b);
    a.fill(73);
    return {b, a, d: new DataView(b, 3), f: new Uint8Array(b, 3, 5)};
  }
  let g = make(4096);
  window.batch = count => {
    let completed = 0;
    for (let i = 0; i < count; i++) {
      const old = g.b;
      g = move ? structuredClone(g, {transfer: [old]}) : structuredClone(g);
      if (old.detached !== move || g.b === old || g.a.buffer !== g.b || g.d.buffer !== g.b ||
          g.f.buffer !== g.b || g.f[0] !== 73 + i || g.d.getUint8(0) !== 73 + i) throw Error('handoff');
      g.f[0]++;
      completed++;
    }
    return JSON.stringify([completed, g.a[3]]);
  };
  batch(8);
  g = make(1048576);
  window.verify = () => g.b.resizable === rab && g.b.maxByteLength === 1048576 + (rab ? 64 : 0) &&
    g.a.length === 1048576 && g.a.every((x, i) => x === (i === 3 ? 105 : 73)) ? 'ok' : 'bad';
  return String(checks);
})'''


def footprint(pid):
    # Darwin rusage_info_v4: physical bytes, not process-tree RSS.
    buf = (ctypes.c_uint64 * 40)()
    if ctypes.CDLL(None).proc_pid_rusage(pid, 4, buf) or not 0 < buf[9] <= buf[30]:
        raise RuntimeError('missing RV8 physical footprint')
    return dict(current=buf[9], lifetime_peak=buf[30])


def sample(evaluate, mode, pid):
    checks = int(evaluate(f'{SETUP}({json.dumps(mode)})'))
    if checks != 21:
        raise ValueError(f'{mode}: incomplete setup ({checks})')
    time.sleep(0.25)
    before = footprint(pid) if pid else None
    start = time.perf_counter_ns()
    result = evaluate('batch(32)')
    elapsed = time.perf_counter_ns() - start
    after = footprint(pid) if pid else None
    operations, value = json.loads(result)
    verified = evaluate('verify()')
    if (operations, value, verified) != (32, 105, 'ok') or elapsed <= 0:
        raise ValueError(f'{mode}: {result}, bytes {verified}')
    row = dict(checks=checks, operations=operations, value=value, verified=verified, request_ms=elapsed / 1e6)
    if pid:
        row['rv8_physical_bytes'] = dict(before=before, after=after)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    parser.add_argument('--smoke', action='store_true', help='one full-size round instead of six')
    args = parser.parse_args()
    if filecmp.cmp(args.baseline, args.candidate, shallow=False):
        parser.error('choose distinct renderer builds')
    binaries = {'baseline': args.baseline, 'candidate': args.candidate}
    engines = [*binaries, 'chromium', 'firefox', 'webkit']
    with sync_playwright() as driver:
        for i in range(1 if args.smoke else 6):
            for j, mode in enumerate(('rab-transfer', 'fixed-transfer', 'rab-copy')):
                for name in (reversed(engines) if (i + j) % 2 else engines):
                    local = name in binaries
                    session = rv8(binaries[name]) if local else reference(getattr(driver, name))
                    # reference() prints the browser version. Keep stdout JSONL only.
                    with redirect_stdout(sys.stderr), session as (pid, evaluate, _):
                        row = sample(evaluate, mode, pid if local and sys.platform == 'darwin' else None)
                    print(json.dumps(dict(round=i, mode=mode, engine=name, **row)), flush=True)


if __name__ == '__main__':
    main()
