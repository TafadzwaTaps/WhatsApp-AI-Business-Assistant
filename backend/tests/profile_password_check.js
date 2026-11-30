// Runs the REAL upChangePassword() from static/dashboard.js against fakes.
const fs=require('fs');
const src=fs.readFileSync(process.argv[2],'utf8').replace(/\r\n/g,'\n');   // either line ending
function grab(re,name){const m=src.match(re);if(!m)throw new Error(name+' not found');return m[0];}
const parts=grab(/function validateNewPasswordInput\([\s\S]*?\n\}\n/,'validateNewPasswordInput')
  +grab(/async function upChangePassword\(\) \{[\s\S]*?\n\}\n/,'upChangePassword');
const eq=(a,b,l)=>{if(a!==b)throw new Error(l+': got '+JSON.stringify(a)+' expected '+JSON.stringify(b));};

async function run(values, server){
  const els={};
  const el=id=>els[id]||(els[id]={value:values[id]??'',textContent:'',disabled:false});
  const calls=[], later=[], toasts=[];
  const env={
    document:{getElementById:el},
    apiFetch:async(path,opts)=>{calls.push([path,opts.method,JSON.parse(opts.body)]);return server();},
    _upSetStatus:(e,msg,type)=>{e.textContent=msg;e.type=type;},
    upCheckPwStrength:()=>{}, toast:m=>toasts.push(m), logout:'LOGOUT',
    setTimeout:(fn)=>later.push(fn),
  };
  const fn=new Function(...Object.keys(env),
    'let _pwSigningOut=false,_upData={};'+parts+';return {go:upChangePassword,out:()=>_pwSigningOut};')(...Object.values(env));
  await fn.go();
  return {calls,later,toasts,status:el('up-pw-status'),button:el('up-pw-btn'),fields:el,signingOut:fn.out()};
}

const good={'up-pass-current':'Old-passphrase-1','up-pass-new':'New-passphrase-2','up-pass-confirm':'New-passphrase-2'};

(async()=>{
  let r=await run(good,()=>({ok:true}));
  eq(r.calls.length,1,'one request');
  eq(r.calls[0][0],'/auth/change-password','endpoint');
  eq(r.calls[0][1],'POST','method');
  eq(JSON.stringify(r.calls[0][2]),JSON.stringify({current_password:'Old-passphrase-1',new_password:'New-passphrase-2'}),'body');
  eq(r.status.type,'ok','success status');
  eq(r.signingOut,true,'stops further requests');
  eq(r.later[0],'LOGOUT','signs out');
  eq(r.fields('up-pass-new').value,'','clears the field');
  eq(r.button.disabled,true,'cannot be pressed twice');

  r=await run(good,()=>{throw new Error('Current password is incorrect');});
  eq(r.status.type,'err','refused');
  eq(/Current password is incorrect/.test(r.status.textContent),true,'shows the reason');
  eq(r.later.length+r.toasts.length,0,'no success, no sign-out');
  eq(r.signingOut,false,'still signed in');
  eq(r.button.disabled,false,'can retry');
  eq(r.fields('up-pass-new').value,'New-passphrase-2','keeps the field');

  r=await run(good,()=>null);                       // the request helper returns null when the session is gone
  eq(r.status.type,'err','null is not success');
  eq(r.later.length,0,'no sign-out message');

  r=await run({...good,'up-pass-confirm':'different'},()=>({ok:true}));
  eq(r.calls.length,0,'mismatch is not sent');
  eq(r.status.type,'err','mismatch status');
  console.log('profile password OK');
})().catch(e=>{console.error(e.message);process.exit(1);});
