const cases=[], results={}, N=30000;
for(const size of [0,1,4,32]) for(const [group,key,absent] of [
  ['common','title','width'],['short','key47','key48'],['long','data-component-navigation-target-47','data-component-navigation-target-48']
]) {
  const d=document.createElement('div');
  for(let i=1;i<size;i++) d.setAttribute(group==='long'?'data-component-navigation-target-'+String(i).padStart(2,'0'):'key'+String(i).padStart(2,'0'),'x');
  if(size) d.setAttribute(key,'ok');
  if(d.getAttributeNames().length!==size)throw Error('wrong size');
  for(const op of ['get','has']) for(const hit of size?[true,false]:[false]) {
    const name=hit?key:absent, label=[group,size,op,hit?'hit':'miss'].join('/');
    cases.push([label,d,name,op,hit]);
  }
}
function measure([label,d,name,op,hit],n){
  let sum=0;
  const start=performance.now();
  if(op==='get')for(let i=0;i<n;i++){
    const v=d.getAttribute(name);sum+=v===null?0:v==='ok'?1:2;
  }else for(let i=0;i<n;i++)sum+=d.hasAttribute(name)?1:0;
  const dt=performance.now()-start;
  if(sum!==Number(hit)*n)throw Error(label+' bad sum '+sum);
  return [dt,sum];
}
for(const c of cases)measure(c,1000);
let seed=Number(location.search.slice(1))+1;
for(let i=cases.length-1;i>0;i--){seed=seed*16807%2147483647;const j=seed%(i+1);[cases[i],cases[j]]=[cases[j],cases[i]]}
for(const c of cases)results[c[0]]=measure(c,N);
globalThis.__rv8_wpt=JSON.stringify({N,results});
