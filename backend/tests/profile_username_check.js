// Runs the REAL saveUsername() from static/dashboard.js against fakes.
const fs=require('fs');
const src=fs.readFileSync(process.argv[2],'utf8').replace(/\r\n/g,'\n');   // either line ending
const found=src.match(/async function saveUsername\(\) \{[\s\S]*?\n\}\n/);
if(!found)throw new Error('saveUsername not found');
const eq=(a,b,l)=>{if(a!==b)throw new Error(l+': got '+JSON.stringify(a)+' expected '+JSON.stringify(b));};

async function run(values, server, available=true){
  const els={};
  const el=id=>els[id]||(els[id]={value:values[id]??'',textContent:'',disabled:false});
  const calls=[], later=[], toasts=[];
  const env={
    document:{getElementById:el},
    apiFetch:async(path,opts)=>{calls.push([path,opts.method,JSON.parse(opts.body)]);return server();},
    _upSetStatus:(e,msg,type)=>{e.textContent=msg;e.type=type;},
    toast:m=>toasts.push(m), logout:'LOGOUT', setTimeout:(fn)=>later.push(fn),
  };
  const fn=new Function(...Object.keys(env),
    'let _pwSigningOut=false,_upData={},_upUsernameAvailable='+available+';'+found[0]
    +'return {go:saveUsername,out:()=>_pwSigningOut};')(...Object.values(env));
  await fn.go();
  return {calls,later,toasts,status:el('up-username-status'),button:el('up-username-btn'),fields:el,signingOut:fn.out()};
}

const good={'up-new-username':' New_Name ','up-username-current-pass':'Old-passphrase-1'};

(async()=>{
  let r=await run(good,()=>({ok:true,username:'new_name'}));
  eq(r.calls.length,1,'one request');
  eq(r.calls[0][0],'/auth/change-username','endpoint');
  eq(r.calls[0][1],'POST','method');
  eq(JSON.stringify(r.calls[0][2]),JSON.stringify({current_password:'Old-passphrase-1',new_username:'new_name'}),'body');
  eq(r.status.type,'ok','success status');
  eq(r.status.textContent.includes('@new_name'),true,'names the new sign-in name');
  eq(r.signingOut,true,'stops further requests');
  eq(r.later[0],'LOGOUT','signs out');
  eq(r.fields('up-username-current-pass').value,'','clears the password');
  eq(r.button.disabled,true,'cannot be pressed twice');

  r=await run(good,()=>{throw new Error('Username already in use');});
  eq(r.status.type,'err','refused');
  eq(/already in use/.test(r.status.textContent),true,'shows the reason');
  eq(r.later.length+r.toasts.length,0,'no success, no sign-out');
  eq(r.button.disabled,false,'can retry');

  r=await run(good,()=>null);
  eq(r.status.type,'err','null is not success');
  eq(r.later.length,0,'no sign-out');

  r=await run(good,()=>({}),false);
  eq(r.calls.length,0,'an unavailable name is not sent');
  console.log('profile username OK');
})().catch(e=>{console.error(e.message);process.exit(1);});
