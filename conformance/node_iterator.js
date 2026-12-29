(() => {
  const root = document.createDocumentFragment();
  const a = document.createElement('section'), b = document.createElement('aside');
  root.appendChild(a); root.appendChild(b);
  const keep = window.retained = [], ms = {};
  const operations = 8192;
  function validate(state, position, before) {
    if (root.firstChild !== a || a.nextSibling !== b || root.lastChild !== b ||
        keep.length !== (state === 'empty' ? 0 : 1024)) throw Error(state + ': tree');
    for (const it of keep) {
      if (it.root !== root || it.referenceNode !== position || it.pointerBeforeReferenceNode !== before)
        throw Error(state + ': cursor');
    }
  }
  function sample(state, position, before) {
    validate(state, position, before);
    ms[state] = [];
    for (let j = 0; j < 6; j++) {
      const start = performance.now();
      for (let i = 0; i < operations; i++) {
        root.removeChild(b); root.appendChild(b);
      }
      const elapsed = performance.now() - start;
      validate(state, position, before);
      if (j) ms[state].push(elapsed);
    }
  }
  function enter() {
    for (const it of keep) if (it.nextNode() !== a) throw Error('entry');
  }
  sample('empty', root, true);
  for (let i = 0; i < 1024; i++) keep.push(document.createNodeIterator(root, 1));
  sample('idle', root, true);
  enter(); sample('active', a, false);
  a.remove(); root.insertBefore(a, b);
  sample('reset', root, false);
  enter(); validate('reentry', a, false);
  a.remove(); root.insertBefore(a, b);
  validate('second reset', root, false);
  for (const it of keep) {
    if (it.nextNode() !== a || it.nextNode() !== b || it.nextNode() !== null) throw Error('resume');
  }
  validate('final', b, false);
  return JSON.stringify({ms, operations, resumed: keep.length, final: 'after b'});
})()
