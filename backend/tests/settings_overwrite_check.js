// Runs the REAL loadSettings(), saveAISettings() and saveDeliverySettings() from
// static/dashboard.js against fakes: saving must not erase the stored greeting or delivery fee.
const fs=require('fs');
const src=fs.readFileSync(process.argv[2],'utf8').replace(/\r\n/g,'\n');
const grab=n=>{const m=src.match(new RegExp('async function '+n+'\\(\\) \\{[\\s\\S]*?\\n\\}\\n'));if(!m)throw new Error(n+' not found');return m[0];};
const eq=(a,b,l)=>{if(a!==b)throw new Error(l+': got '+JSON.stringify(a)+' expected '+JSON.stringify(b));};

function page(me){
  const els={}, calls=[];
  const el=id=>els[id]||(els[id]={value:'',checked:false,style:{},textContent:'',options:[]});
  const win={};
  const env={
    window:win, console, localStorage:{getItem:()=>null},
    document:{getElementById:el,querySelectorAll:()=>[],querySelector:()=>null},
    _setVal:(id,v)=>{el(id).value=v;}, _getVal:id=>el(id).value,
    setLoading:()=>{}, toast:()=>{}, _autoDetectServiceMode:()=>false, onBizTypeToggle:()=>{},
    _applyPaymentToggles:()=>{}, loadStripeBillingStatus:()=>{}, loadAcquisitionStats:()=>{},
    setTheme:()=>{}, applyFont:()=>{},
    apiFetch:async(path,opts)=>{
      if(opts&&opts.method==='PATCH'){calls.push(JSON.parse(opts.body));return {};}
      if(path==='/me'){if(me instanceof Error)throw me;return me;}
      return null;
    },
  };
  const body='let _aiTone="friendly";'+grab('loadSettings')+grab('saveAISettings')+grab('saveDeliverySettings')
    +'return {load:loadSettings,ai:saveAISettings,delivery:saveDeliverySettings};';
  return {fns:new Function(...Object.keys(env),body)(...Object.values(env)),el,calls};
}

(async()=>{
  // Stored values are shown, and saving sends them back unchanged.
  let p=page({name:'Shop',welcome_message:'Hello there!',delivery_fee:2.5});
  await p.fns.load();
  eq(p.el('set-welcome-msg').value,'Hello there!','greeting shown');
  eq(p.el('set-delivery-fee').value,'2.5','fee shown');
  await p.fns.ai();   eq(p.calls[0].welcome_message,'Hello there!','greeting kept');
  await p.fns.delivery(); eq(p.calls[1].delivery_fee,2.5,'fee kept');

  // The owner can still change or clear the greeting.
  p.el('set-welcome-msg').value='';
  await p.fns.ai();   eq(p.calls[2].welcome_message,'','greeting can be cleared');

  // A stored fee of 0 stays 0; a blank fee is left out, never turned into 0.
  p=page({name:'Shop',welcome_message:'',delivery_fee:0});
  await p.fns.load(); await p.fns.delivery();
  eq(p.calls[0].delivery_fee,0,'zero fee kept');
  p.el('set-delivery-fee').value='';
  await p.fns.delivery();
  eq('delivery_fee' in p.calls[1],false,'blank fee not sent');

  // If the profile never loaded, neither field is sent, so nothing is erased.
  p=page(new Error('offline'));
  await p.fns.load(); await p.fns.ai(); await p.fns.delivery();
  eq('welcome_message' in p.calls[0],false,'greeting not sent when unloaded');
  eq('delivery_fee' in p.calls[1],false,'fee not sent when unloaded');
  console.log('settings overwrite OK');
})().catch(e=>{console.error(e.message);process.exit(1);});
