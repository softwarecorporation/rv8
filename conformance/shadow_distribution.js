(mode => {
  const make = tag => document.createElement(tag);
  const host = document.body.appendChild(make('div'));
  const root = host.attachShadow({mode:'open', slotAssignment:mode});
  const feed = root.appendChild(make('section'));
  const manual = mode === 'manual';
  const slots = [], items = [], events = [];
  function check(ok, label) { if (!ok) throw Error(mode + ': ' + label); }
  check(root.slotAssignment === mode, 'mode');
  for (let i=0; i<25; i++) {
    const slot = make('slot');
    slot.name = 'field'+i;
    slots.push(root.appendChild(slot));
    if (i===24) break;
    const item = make('span');
    item.slot = slot.name;
    items.push(host.appendChild(item));
    if (manual) slot.assign(item);
  }
  const target = items[7], spare = slots[24];
  function row(i) {
    const card = make('article');
    card.appendChild(make('header')).appendChild(make('span')).textContent = 'Update '+i;
    return card;
  }
  const rows = Array.from({length:32}, (_,i)=>row(i));
  const wrapper = row(32), nested = make('slot'), extra = make('b');
  wrapper.firstChild.appendChild(nested);
  extra.slot = nested.name = 'detail';
  host.appendChild(extra);
  if (manual) nested.assign(extra);
  const fallback = make('em');
  function state(index=7, present=false) {
    for (let i=0; i<slots.length; i++) {
      const expected = i===index ? target : (i===7 || i===24 ? null : items[i]);
      const nodes = slots[i].assignedNodes();
      check(nodes.length===(expected ? 1 : 0) && (!expected ||
        (nodes[0]===expected && expected.assignedSlot===slots[i])), 'assignment '+i);
    }
    check(target.assignedSlot===(slots[index] || null), 'target');
    const list = nested.assignedNodes();
    check(extra.assignedSlot===(present ? nested : null) && list.length===Number(present) &&
      (!present || list[0]===extra), 'nested assignment');
  }
  function expect(names) {
    check(events.slice().sort().join(',')===names, 'events '+events+' expected '+names);
    events.length=0;
  }
  function move(to) {
    if (manual) slots[to].assign(target);
    else target.slot=slots[to].name;
  }
  const steps = [
    () => { state(); root.addEventListener('slotchange', e=>events.push(e.target.name));
            feed.appendChild(rows[0]); state(); },
    () => { expect(''); rows[0].firstChild.setAttribute('title','read'); rows[0].remove(); state(); },
    () => { expect(''); feed.appendChild(wrapper); state(7,true); },
    () => { expect('detail'); wrapper.remove(); state(); },
    () => { expect(''); target.remove(); state(-1); },
    () => { expect('field7'); host.appendChild(target); state(); },
    () => { expect('field7'); move(24); state(24); },
    () => { expect('field24,field7'); move(7); state(); },
    () => { expect('field24,field7'); spare.appendChild(fallback); state(); },
    () => { expect('field24'); fallback.remove(); state(); },
    () => { expect('field24'); state(); }
  ];
  globalThis.step = i => { steps[i](); return String(i); };
  globalThis.batch = (kind,n) => {
    let insert=0, remove=0, start;
    if (kind==='feed') {
      for(let j=0;j<n;j++) {
        start=performance.now();
        for(const card of rows) feed.appendChild(card);
        insert+=performance.now()-start;
        check(feed.childNodes.length===32 && feed.lastChild===rows[31], 'feed insert');
        start=performance.now();
        for(const card of rows) feed.removeChild(card);
        remove+=performance.now()-start;
        check(!feed.firstChild,'feed remove');
      }
      return JSON.stringify({insert,remove});
    }
    start=performance.now();
    if(kind==='host') for(let i=0;i<n;i++){ target.remove(); host.appendChild(target); }
    else if(kind==='reassign') for(let i=0;i<n;i++){ move(24); move(7); }
    else if(kind==='edit') for(let i=0;i<n;i++){ feed.setAttribute('title','new'); feed.removeAttribute('title'); }
    else throw Error(kind);
    return JSON.stringify({[kind]:performance.now()-start});
  };
  globalThis.verify = kind => {
    expect(kind==='host' ? 'field7' : kind==='reassign' ? 'field24,field7' : '');
    state();
    check(!feed.firstChild && !feed.hasAttribute('title') && target.parentNode===host, 'post');
    return 'ok';
  };
  globalThis.dispose = () => { host.remove(); return 'ok'; };
  return String(steps.length);
})
