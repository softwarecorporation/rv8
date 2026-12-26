(() => {
  const t = document.createElement('div'), e = new Event('probe', {cancelable:true});
  let log = [], error = new Error('listener'), seen = 0;
  function check(v) { if (!v) throw new Error('bad control '+log.join()); }
  const nested = new Event('probe');
  const obj = {get handleEvent() {
    log.push('get');
    return function(x) {
      log.push(this === obj && x.currentTarget === t && arguments.length === 1 ? (x === nested ? 'inner' : 'outer') : 'bad');
      return false;
    };
  }};
  t.addEventListener('probe',function(x) {
    log.push(this === t && x === e ? 'once' : 'bad');
    t.dispatchEvent(nested);
    log.push(e.currentTarget === t && nested.currentTarget === null ? 'restored' : 'bad');
    return {ignored:x};
  }, {once:true});
  t.addEventListener('probe', obj);
  check(t.dispatchEvent(e));
  t.removeEventListener('probe',obj);
  function report(x) { if (x.error === error) { seen++; x.preventDefault(); } }
  window.addEventListener('error', report);
  t.addEventListener('probe', () => {throw error}, {once:true});
  t.addEventListener('probe', () => log.push('continued'), {once:true});
  check(t.dispatchEvent(e) && t.dispatchEvent(e));
  window.removeEventListener('error', report);
  t.onclick = () => false;
  check(!t.dispatchEvent(new Event('click',{cancelable:true})));
  const shared = {};
  window.test = (mode, ms, fixed) => {
    let hits=0, n=0;
    const target=document.createElement('div'), event=new Event('x');
    const count=mode==='empty'?0:8;
    for(let i=0;i<count;i++) {
      const f=function(x){
        hits += x===event;
        if(mode==='fresh') return {i,x};
        if(mode==='shared') return shared;
        if(mode==='number') return hits;
      };
      target.addEventListener('x', mode==='object'?{handleEvent:f}:f);
    }
    const start=performance.now();
    do {
      for(let j=0;j<128;j++) target.dispatchEvent(event);
      n+=128;
    } while(fixed?n<fixed:performance.now()-start<ms);
    const elapsed=performance.now()-start;
    check(hits===count*n && event.currentTarget===null);
    return JSON.stringify({n,hits,elapsed});
  };
  return JSON.stringify([log,seen]);
})()
