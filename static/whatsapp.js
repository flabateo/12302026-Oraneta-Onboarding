(() => {
  const root=document.getElementById('wa'), status=document.getElementById('wa-status');
  const prepare=document.getElementById('wa-prepare'), connect=document.getElementById('wa-connect');
  let sdk=false, state=null, config=null, selected=null, active=false, sent=false, code=null, assets=null, diagnostic=null, timer=null;
  const ready=()=>{connect.disabled=!(sdk&&state&&!active&&!sent);};
  const sessionMessage=()=>sdk?'Sesión preparada. Continúa con Meta.':'Sesión preparada. Esperando al SDK de Meta…';
  window.fbAsyncInit=()=>{FB.init({appId:root.dataset.app,version:root.dataset.version,autoLogAppEvents:false,xfbml:false});sdk=true;if(state&&!active&&!sent)status.textContent=sessionMessage();ready();};
  if(window.FB)window.fbAsyncInit();
  async function post(url,data){
    const r=await fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({...data,csrf:root.dataset.csrf})});
    const result=await r.json();
    if(!r.ok)throw new Error(typeof result.detail==='string'?result.detail:'No se pudo completar la solicitud.');
    return result;
  }
  function reset(){
    clearTimeout(timer);state=config=selected=code=assets=diagnostic=null;active=false;sent=false;
    prepare.disabled=true;ready();
    status.textContent='No fue posible completar la autorización. Solicita un nuevo enlace a Oraneta.';
  }
  prepare.addEventListener('click',async()=>{
    if(!document.getElementById('wa-consent').checked){status.textContent='Elige una modalidad y confirma la autorización.';return;}
    prepare.disabled=true;root.querySelectorAll('input').forEach(el=>el.disabled=true);
    try{
      const r=await post('/auth/whatsapp/session',{consent:true});
      state=r.state;config=r.config_id;selected=r.mode;status.textContent=sessionMessage();ready();
    }catch(e){status.textContent=e.message;reset();}
  });
  async function finish(){
    if(!active||sent||(!diagnostic&&!(assets&&code)))return;
    sent=true;clearTimeout(timer);ready();status.textContent='Verificando los identificadores con Meta…';
    try{
      const r=await post('/auth/whatsapp/result',{state,authorization_code:code,assets,diagnostic});
      code=null;window.location.assign(r.next);
    }catch(e){status.textContent=e.message;reset();}
  }
  window.addEventListener('message',event=>{
    if(!active||sent)return;
    try{
      const origin=new URL(event.origin);
      if(origin.protocol!=='https:'||!(origin.hostname==='facebook.com'||origin.hostname.endsWith('.facebook.com')))return;
      const d=typeof event.data==='string'?JSON.parse(event.data):event.data;
      if(d?.type!=='WA_EMBEDDED_SIGNUP')return;
      if(['FINISH','FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING'].includes(d.event)){
        const a=d.data||{}; assets={event:d.event,waba_id:a.waba_id,phone_number_id:a.phone_number_id,business_id:a.business_id,waac_id:a.waac_id};
      }else if(['CANCEL','ERROR'].includes(d.event)){diagnostic={event:d.event};}
      finish();
    }catch{}
  });
  connect.addEventListener('click',()=>{
    if(!state||!sdk||active)return;
    active=true;ready(); status.textContent='Completa la autorización en la ventana de Meta.';
    timer=setTimeout(()=>{if(!sent){diagnostic={event:'TIMEOUT'};finish();}},12*60*1000);
    const extras={setup:{}};
    if(selected==='coexistence')extras.featureType='whatsapp_business_app_onboarding';
    // La versión 4 se determina por la configuración de Facebook Login for Business.
    try{FB.login(r=>{
      code=r?.authResponse?.code||null;
      if(!code){setTimeout(()=>{if(!sent&&!code){diagnostic={event:assets?'ERROR':'CANCEL'};finish();}},1500);}
      finish();
    },{config_id:config,response_type:'code',override_default_response_type:true,extras});}
    catch(e){status.textContent='No fue posible abrir el registro de Meta.';reset();}
  });
})();
