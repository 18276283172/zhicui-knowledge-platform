/* QR images are cropped from the official page and kept only in this live dialog. */
(function(){
 'use strict';
 let box, image, message, loading, refresh, external, timer, serial=0, requestBusy=false, completed=false;
 const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
 function button(text,action,cls='secondary'){const b=el('button',text,cls);b.type='button';b.onclick=action;return b}
 async function call(action){return requestJson('/api/login/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'},12000)}
 function show(status){
   renderLoginStatus(status);message.textContent=status.notice||status.message||'正在准备小红书二维码…';
   const busy=status.checking||status.busy||requestBusy;
   refresh.disabled=external.disabled=busy;
   const valid=typeof status.qr_image==='string'&&/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(status.qr_image);
   if(status.state==='logged_in'){
     completed=true;image.removeAttribute('src');image.hidden=true;loading.hidden=false;loading.className='xhs-qr-placeholder success';loading.replaceChildren(el('span','✓'),el('strong','小红书连接成功'),el('small','登录已保存，可以搜索和采集'));message.textContent='登录浏览器已自动关闭，资料已释放。';refresh.hidden=external.hidden=true;return;
   }
   if(valid){image.src=status.qr_image;image.hidden=false;loading.hidden=true}
   else if(!busy){image.removeAttribute('src');image.hidden=true;loading.hidden=false;loading.className='xhs-qr-placeholder';loading.replaceChildren(el('span',status.state==='verification_required'?'!':'▧'),el('strong',status.state==='profile_in_use'?'登录资料正被使用':status.state==='verification_required'?'需要在小红书完成验证':'正在等待小红书二维码'),el('small',status.state==='profile_in_use'?'关闭手动登录浏览器后，可直接重试。':'二维码加载较慢时，可在浏览器中继续。'))}
 }
 async function tick(token){
   if(!box?.open||token!==serial||completed)return;
   try{let status=await requestJson('/api/login/qr',{},10000);if(token!==serial||!box.open)return;show(status);if(!status.checking&&!status.busy&&!requestBusy&&status.browser==='web_login'){await call('poll')}}catch(e){if(token===serial&&box.open){message.textContent='读取登录状态失败：'+e.message;refresh.disabled=external.disabled=false}}
   if(token===serial&&box.open&&!completed)timer=setTimeout(()=>tick(token),1500);
 }
 async function perform(action){if(requestBusy||completed)return;const token=serial;requestBusy=true;refresh.disabled=external.disabled=true;image.removeAttribute('src');image.hidden=true;loading.hidden=false;message.textContent=action==='open'?'正在打开小红书验证浏览器…':'正在准备小红书扫码登录…';try{const status=await call(action);if(box.open&&token===serial)show(status)}catch(e){if(box.open&&token===serial)message.textContent=e.message}finally{if(token===serial){requestBusy=false;if(box.open){refresh.disabled=external.disabled=Boolean(loginSnapshot.checking||loginSnapshot.busy);clearTimeout(timer);timer=setTimeout(()=>tick(token),400)}}}}
 async function close(){clearTimeout(timer);serial++;image?.removeAttribute('src');if(!completed){try{await call('cancel')}catch(e){document.getElementById('login-message').textContent='关闭登录窗口未完成，请点击“检查登录”重试。'}}refreshLoginStatus()}
 window.openXhsQrLogin=async function(){
   if(box?.open){box.focus();return}
   if(box)box.remove();completed=false;requestBusy=false;serial++;
   box=el('dialog',undefined,'collab-dialog xhs-qr-dialog');box.id='xhs-qr-dialog';box.setAttribute('aria-labelledby','xhs-qr-title');
   const head=el('div',undefined,'collab-head'),title=el('h2','连接小红书');title.id='xhs-qr-title';head.append(title,button('关闭',()=>box.close()));box.append(head,el('span','扫码登录 · 登录后自动保存','xhs-qr-kicker'),el('p','打开手机小红书 App，扫一扫下方二维码，并在手机上确认。','xhs-qr-intro'));
   const frame=el('div',undefined,'xhs-qr-frame');image=el('img');image.id='xhs-qr-image';image.alt='小红书官方页面的登录二维码';image.hidden=true;loading=el('div',undefined,'xhs-qr-placeholder');loading.append(el('span','▧'),el('strong','正在获取二维码'),el('small','首次打开可能需要几秒'));frame.append(image,loading);box.append(frame);
   message=el('p','正在准备扫码登录…','xhs-qr-message');message.id='xhs-qr-message';message.setAttribute('role','status');const actions=el('div',undefined,'xhs-qr-actions');refresh=button('刷新二维码',()=>perform('qr-refresh'));refresh.id='xhs-qr-refresh';external=button('在浏览器中验证',()=>perform('open'));external.id='xhs-qr-external';actions.append(refresh,external);box.append(message,actions,el('p','二维码由小红书实时提供，失效后点击刷新。遇到滑块验证，请在浏览器中完成。关闭弹窗会释放登录浏览器。','xhs-qr-footnote'));box.addEventListener('close',close);document.body.append(box);box.showModal();clearTimeout(loginTimer);await perform('qr-open');
 };
 const previousRender=renderLoginStatus;
 window.renderLoginStatus=function(status){previousRender(status);const open=document.getElementById('login-open');open.disabled=loginRequestPending||status.checking||status.busy;open.textContent=status.can_finish?'查看扫码窗口':'扫码登录小红书'};
})();
