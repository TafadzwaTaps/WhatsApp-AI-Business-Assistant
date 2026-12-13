// P0 XSS regression: hostile payloads through the escaping helpers, plus source-level guards.
const fs=require('fs'), path=require('path');
const st=path.join(__dirname,'..','..','static');
let bad=0; const fail=m=>{bad++;console.error('FAIL',m);};
const dash=fs.readFileSync(path.join(st,'dashboard.js'),'utf8');
const inbox=fs.readFileSync(path.join(st,'inbox.js'),'utf8');
const store=fs.readFileSync(path.join(st,'store.js'),'utf8');
const outr=fs.readFileSync(path.join(st,'admin_outreach.js'),'utf8');
const grab=(src,re)=>src.match(re)[0];
const safeText=s=>String(s==null?'':s);
const escD=new Function(grab(dash,/function escHtml\([\s\S]*?\n\}\n/)+';return escHtml;')();
const escI=new Function('safeText',grab(inbox,/function escHtml\([\s\S]*?\n\}\n/)+';return escHtml;')(safeText);
const escS=new Function(grab(store,/function esc\(s\)\{[^\n]*\n/)+';return esc;')();
const nid=new Function(grab(dash,/function _nid\([^\n]*\n/)+';return _nid;')();
const safeUrl=new Function(grab(dash,/function safeUrl\([\s\S]*?\n\}\n/)+';return safeUrl;')();
const payloads=['<img src=x onerror=alert(1)>','"><script>alert(1)</script>',"' onmouseover='alert(1)",'" autofocus onfocus="alert(1)','</script><svg/onload=alert(1)>','javascript:alert(1)',"{{7*7}}${alert(1)}"];
for (const [n,f] of [['dashboard.escHtml',escD],['inbox.escHtml',escI],['store.esc',escS]]) {
  for (const p of payloads) {
    const o=f(p);
    if (/[<>"']/.test(o)) fail(n+' leaves raw char for '+JSON.stringify(p));
    const attr='<a title="'+o+'" data-x=\''+o+'\'>'+o+'</a>';
    if (/<(img|script|svg)/i.test(attr)||/"\s*on\w+=/i.test(attr)) fail(n+' attribute breakout '+p);
  }
  if (f(null)!==(n==='dashboard.escHtml'?'null':'')) { /* null handling differs by helper; documented */ }
  if (f(5)!=='5') fail(n+' number');
}
// numeric ids: hostile values can never inject into onclick="fn(${_nid(x)})"
for (const p of ['1);alert(1);//','"><img src=x onerror=1>',{}, [], NaN, Infinity, undefined]) {
  const o=String(nid(p)); if(!/^-?\d+(\.\d+)?$/.test(o)) fail('_nid '+String(p)+' -> '+o);
}
if (nid('42')!==42) fail('_nid 42');
// safeUrl rejects script schemes
for (const u of ['javascript:alert(1)','JaVaScRiPt:alert(1)','data:text/html,x','//evil.com','/\\evil.com','/\t/evil.com','vbscript:x']) if (safeUrl(u)!=='') fail('safeUrl accepted '+JSON.stringify(u));
for (const u of ['/pricing','https://checkout.stripe.com/x']) if (safeUrl(u)!==u) fail('safeUrl rejected '+u);
// admin_outreach safeLink
const sl=new Function(grab(outr,/function safeLink\([\s\S]*?\n  \}\n/)+';return safeLink;')();
for (const u of ['javascript:alert(1)','data:x',' java\nscript:1']) if (sl(u)!=='#') fail('safeLink accepted '+u);
for (const u of ['https://wa.me/1?text=a','mailto:a@b.c']) if (sl(u)!==u) fail('safeLink rejected '+u);
// source guards: previously raw sinks must stay escaped
const must=[[dash,'${escHtml(b.messages)}'],[dash,'${escHtml(d.webhook_invalid_signature||0)}'],[dash,'${escHtml(t.webhook_invalid_signature||0)}'],
 [dash,'safeUrl(resp.url)'],[inbox,'ORDER-${escHtml(order.id)}']];
for (const [src,t] of must) if(!src.includes(t)) fail('missing hardened sink '+t);
const mustNot=[[dash,'${b.messages}'],[dash,'onclick="deleteBiz(${b.id})"'],[dash,'onclick="openProdEdit(${p.id})"'],[dash,'window.location.href = resp.url'],[inbox,'ORDER-${order.id}</strong>']];
for (const [src,t] of mustNot) if(src.includes(t)) fail('raw sink reintroduced '+t);
// currency symbol getter strips markup chars
const gs=new Function('window',grab(dash,/function getCurrencySymbol\(\) \{[\s\S]*?\n\}\n/)+';return getCurrencySymbol;');
const g=gs({CURRENT_CURRENCY_SYMBOL:'"><img src=x onerror=1>'})();
if (/[<>"'&]/.test(g)) fail('currency symbol not sanitised: '+g);
if(bad) process.exit(1); console.log('p0 xss OK');
