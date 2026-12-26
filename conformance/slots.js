((small,seed)=>{
  if ('probe' in window) throw Error('stale document');
  const large=small?24:8192, size=large+4, length=small?96:24576;
  const nodes=[],kids=[],ids=[],saved=new WeakMap(),orders={};
  function check(ok,label){if(!ok)throw Error(label)}
  for(let i=0;i<size;i++){
    const p=document.createElement('div'), c=p.appendChild(document.createTextNode('v'+i));
    ids.push(p.id='row'+i);nodes.push(p);kids.push(c);saved.set(p,c);
  }
  for(const k of ['1','2','3','large','random']){
    const a=[],b=[],names=[];
    for(let j=0;j<length;j++){
      seed=(Math.imul(seed,1664525)+1013904223)>>>0;
      const i=k==='random'?seed>>>31:j%(k==='large'?large:Number(k));
      a.push(nodes[i]);b.push(kids[i]);names.push(ids[i]);
    }
    orders[k]={a,b,names};
  }
  const [p,q]=nodes,[x,y]=kids, get=Object.getOwnPropertyDescriptor(Node.prototype,'firstChild').get;
  const tempNodes=nodes.slice(large,large+2), tempNames=['data-left','data-right'];
  tempNodes.forEach((e,i)=>e.setAttribute(tempNames[i],'v'));
  let calls=0,held=[],created=[];
  const key={toString(){calls++;check(q.firstChild===y&&p.id===ids[0],'reentry');return 'id'}};
  function verify(){
    for(let i=0;i<size;i++){
      const n=nodes[i];
      check(n.firstChild===kids[i]&&kids[i].parentNode===n&&saved.get(n)===kids[i]&&n.id===ids[i]&&n.ownerDocument===document,'identity '+i);
    }
    q.appendChild(x);p.appendChild(y);check(get.call(p)===y&&get.call(q)===x,'swap');
    p.appendChild(x);q.appendChild(y);
    const foreign=document.implementation.createHTMLDocument('other');
    foreign.adoptNode(q);check(q.ownerDocument===foreign&&get.call(q)===y,'adopt');document.adoptNode(q);
    let rejects=0;
    for(const bad of [{},Object.create(p),new Proxy(p,{}),p.getAttributeNames()]){
      try{get.call(bad)}catch(e){if(e instanceof TypeError)rejects++;else throw e}
    }
    check(rejects===4,'bad receiver '+rejects);
    const token={};let caught=false;calls=0;
    try{p.getAttribute({toString(){
      const a=q.getAttributeNames();check(a.length===1&&a[0]==='id'&&p.getAttribute(key)===ids[0],'nested array');
      throw token;
    }})}catch(e){caught=e===token}
    check(caught&&calls===1&&p.firstChild===x&&q.firstChild===y&&q.ownerDocument===document,'restore');
    return String(size);
  }
  function run(name,n,timed){
    let hits=0;calls=0;
    const [op,k]=name.split(':');
    const batch=orders[k];
    if(op==='create')created=new Array(n);
    if(op==='temp')held=new Array(n);
    const start=timed?performance.now():0;
    if(op==='child'||op==='id'){
      const {a,b,names}=batch;
      for(let r=0;r<n;r++){
        if(op==='child'){for(let j=0;j<a.length;j++)hits+=a[j].firstChild===b[j]}
        else{for(let j=0;j<a.length;j++)hits+=a[j].id===names[j]}
      }
    }else if(op==='create'){
      for(let i=0;i<n;i++)created[i]=document.createElement('div');
      hits=created.length;
    }else if(op==='nested'){
      for(let i=0;i<n;i++)hits+=p.getAttribute(key)===ids[0];
    }else if(op==='temp'){
      for(let i=0;i<n;i++){
        const j=i&1, a=held[i]=tempNodes[j].getAttributeNames();
        hits+=a.length===2&&a[0]==='id'&&a[1]===tempNames[j]&&tempNodes[j].firstChild===kids[large+j];
      }
    }else throw Error(name);
    const ms=timed?performance.now()-start:null;
    check(hits===n*(batch?length:1)&&calls===(op==='nested'?n:0),name+' hits '+hits+' calls '+calls);
    return JSON.stringify([hits,ms]);
  }
  function post(name,n){
    if(name==='create'){
      check(new Set(created).size===n&&created.every(e=>e.localName==='div'&&e.ownerDocument===document&&e.firstChild===null),'created');
      created=[];
    }else if(name==='temp'){
      held[0][0]='changed';
      check(new Set(held).size===n&&held.every((a,i)=>Array.isArray(a)&&a[0]===(i?'id':'changed')&&a[1]===tempNames[i&1])&&tempNodes[0].getAttributeNames()[0]==='id','temporary');
      held=[];
    }
    check(p.firstChild===x&&q.firstChild===y,'post '+name);return 'ok';
  }
  window.probe={run,post,verify,prepare(name,n){
    for(let i=large;i<size;i++)for(let j=0;j<6;j++)check(nodes[i].firstChild===kids[i],'seed');
    const result=run(name,n,false);post(name,n);return result;
  }};
  return verify();
})
