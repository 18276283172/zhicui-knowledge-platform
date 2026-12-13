/* Account session gates legacy requests; every operation is checked again by the server. */
(function(){
 'use strict';
 const nativeFetch=window.fetch.bind(window);
 let state=null,readyResolve;
 const ready=new Promise(resolve=>{readyResolve=resolve});
 const roles={owner:'团队管理员',editor:'可编辑成员',viewer:'只读成员'};
 const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
 const button=(text,action)=>{const n=el('button',text,'secondary');n.type='button';n.addEventListener('click',action);return n};
 window.fetch=async function(input,options){
   const url=new URL(typeof input==='string'?input:input.url,location.href);
   if(url.origin!==location.origin||!url.pathname.startsWith('/api/'))return nativeFetch(input,options);
   if(!url.pathname.startsWith('/api/auth/'))await ready;
   const init=Object.assign({},options||{}),headers=new Headers(init.headers||(input instanceof Request?input.headers:undefined));
   headers.set('X-Zhicui-Request','1');
   if(state){headers.set('X-CSRF-Token',state.csrf);headers.set('X-Zhicui-Workspace',state.workspace.id)}
   init.headers=headers;
   const response=await nativeFetch(input,init);
   if(response.status===401&&state){state=null;location.reload()}
   if(response.status===409&&state){
     const data=await response.clone().json().catch(()=>({}));
     if((data.error||'').includes('工作区已切换')){alert(data.error);location.reload()}
   }
   return response;
 };
 async function call(path,body){
   const headers={'X-Zhicui-Request':'1','Content-Type':'application/json'};
   if(state){headers['X-CSRF-Token']=state.csrf;headers['X-Zhicui-Workspace']=state.workspace.id}
   const response=await nativeFetch('/api/'+path,{method:body===undefined?'GET':'POST',headers,body:body===undefined?undefined:JSON.stringify(body)});
   const data=await response.json();if(!response.ok)throw new Error(data.error||'操作失败');return data;
 }
 function message(node,text,error){node.textContent=text||'';node.className='collab-message'+(error?' error':'')}
 function label(text,input){const n=el('label',text);n.append(input);return n}
 function input(id,placeholder,type='text'){const n=el('input');n.id=id;n.type=type;n.placeholder=placeholder||'';return n}
 function dialog(id,title){const n=el('dialog',undefined,'collab-dialog');n.id=id;const head=el('div',undefined,'collab-head');head.append(el('h2',title),button('关闭',()=>n.close()));n.append(head);document.body.append(n);return n}

 function smsFields(prefix,sendPath,extra=()=>({})){
   const phone=input(prefix+'-phone','请输入中国大陆手机号','tel');phone.required=true;phone.autocomplete='tel-national';phone.maxLength=16;phone.inputMode='tel';
   const code=input(prefix+'-code','6位数字验证码','text');code.required=true;code.pattern='[0-9]{6}';code.maxLength=6;code.inputMode='numeric';code.autocomplete='one-time-code';
   const notice=el('p','','auth-sms-notice');notice.setAttribute('role','status');
   const row=el('div',undefined,'auth-code-row');let challenge='',cooldown=0,sending=false;
   const send=button('获取验证码',async()=>{
     if(sending||cooldown>Date.now())return;
     if(!/^((\+?86)?1[3-9][0-9]{9})$/.test(phone.value.trim().replace(/[ -]/g,''))){notice.textContent='请输入有效的中国大陆手机号。';phone.focus();return}
     const params=extra();if(params===null)return;
     sending=true;send.disabled=true;phone.disabled=true;notice.textContent='正在发送…';
     try{const data=await call(sendPath,{phone:phone.value,...params});challenge=data.challenge_id;cooldown=Date.now()+data.retry_after*1000;notice.textContent=data.message+' 验证码5分钟内有效。';tick()}
     catch(e){notice.textContent=e.message;send.disabled=false}
     finally{sending=false;phone.disabled=false}
   });send.id=prefix+'-send';
   function tick(){const left=Math.max(0,Math.ceil((cooldown-Date.now())/1000));send.textContent=left?left+'秒后重发':'重新获取';send.disabled=left>0;if(left&&send.isConnected)setTimeout(tick,1000)}
   phone.addEventListener('input',()=>{challenge='';code.value='';notice.textContent='手机号变更后，请重新获取验证码。'});
   row.append(code,send);
   return {phone,code,send,notice,phoneLabel:label('手机号',phone),codeLabel:label('验证码',row),payload:()=>({phone:phone.value,code:code.value,challenge_id:challenge})};
 }

 async function loginScreen(){
   let options={sms_enabled:false};try{options=await call('auth/options')}catch(e){}
   const screen=el('section');screen.id='auth-screen';const card=el('form',undefined,'auth-card');
   const logo=el('div','萃','auth-logo'),heading=el('h1','登录知萃'),description=el('p','登录后管理个人资料，与团队共享知识。');
   const username=input('auth-username','字母、数字或下划线');username.required=true;username.autocomplete='username';username.maxLength=32;
   const name=input('auth-name','团队中显示的名字');name.maxLength=60;const nameLabel=label('显示名称',name);nameLabel.hidden=true;
   const password=input('auth-password','至少8个字符','password');password.required=true;password.minLength=8;password.maxLength=128;password.autocomplete='current-password';
   let register=false,mode=options.sms_enabled?'phone':'password';
   const submit=el('button','登录'),error=el('p','','auth-error');error.setAttribute('role','alert');
   const credentials=el('div');credentials.append(label('账号',username),nameLabel,label('密码',password));
   const sms=smsFields('auth','auth/sms/send'),phoneFields=el('div');phoneFields.append(sms.phoneLabel,sms.codeLabel,sms.notice);
   const toggle=button('没有账号？注册一个',()=>{register=!register;render()});toggle.className='auth-toggle';
   const tabs=el('div',undefined,'auth-methods');tabs.setAttribute('aria-label','登录方式');
   const phoneTab=button('手机号验证码',()=>{mode='phone';register=false;render()}),passwordTab=button('账号密码',()=>{mode='password';render()});
   phoneTab.id='auth-mode-phone';passwordTab.id='auth-mode-password';tabs.append(phoneTab,passwordTab);tabs.hidden=!options.sms_enabled;
   const tip=el('small');
   function render(){
     const mobile=mode==='phone';credentials.hidden=mobile;phoneFields.hidden=!mobile;toggle.hidden=mobile;
     username.required=password.required=!mobile;sms.phone.required=sms.code.required=mobile;
     username.disabled=password.disabled=name.disabled=mobile;sms.phone.disabled=sms.code.disabled=!mobile;
     nameLabel.hidden=!register;heading.textContent=register?'创建知萃账号':'登录知萃';
     submit.textContent=mobile?'验证并登录':register?'注册并进入':'登录';
     toggle.textContent=register?'已有账号？返回登录':'没有账号？注册一个';
     password.autocomplete=register?'new-password':'current-password';error.textContent='';
     phoneTab.classList.toggle('active',mobile);passwordTab.classList.toggle('active',!mobile);
     phoneTab.setAttribute('aria-pressed',String(mobile));passwordTab.setAttribute('aria-pressed',String(!mobile));
     tip.textContent=mobile?'未注册的手机号验证后将自动创建普通用户账号。已有账号请先用账号密码登录，在“账号安全”中绑定手机号，以沿用原有知识库和团队。':'注册账号均为普通用户，可管理自己的资料。首个账号继承已有本地知识库；后续账号拥有独立的个人空间。团队资料仅对团队成员开放。';
   }
   card.append(logo,heading,description,tabs,phoneFields,credentials,error,submit,toggle,tip);render();
   card.addEventListener('submit',async event=>{event.preventDefault();submit.disabled=true;error.textContent='正在验证…';try{
     if(mode==='phone'){const data=sms.payload();if(!data.challenge_id)throw new Error('请先获取此手机号的验证码。');await call('auth/sms/login',data)}
     else await call(register?'auth/register':'auth/login',{username:username.value,password:password.value,name:name.value});
     location.reload()
   }catch(e){error.textContent=e.message;submit.disabled=false}});
   screen.append(card);document.body.append(screen);(mode==='phone'?sms.phone:username).focus();
 }

 async function accountSecurity(){
   let box=document.getElementById('account-security');if(box)box.remove();box=dialog('account-security','账号安全');
   box.append(el('p','当前账号：@'+state.user.username,'collab-note'));
   if(state.user.phone){box.append(el('p','已绑定手机号：'+state.user.phone,'security-phone'),el('p','可以使用这个手机号接收验证码登录，知识库、团队身份与原账号保持一致。','collab-note'));box.showModal();return}
   const form=el('form'),notice=el('p','','collab-message');notice.setAttribute('role','status');
   const password=input('bind-password','输入当前账号密码','password');password.required=true;password.maxLength=128;password.autocomplete='current-password';
   const sms=smsFields('bind','auth/phone/send',()=>{if(!password.value){message(notice,'请先输入当前账号密码。',true);password.focus();return null}return {password:password.value}});
   const save=el('button','验证并绑定手机号');save.id='bind-submit';
   form.append(el('p','绑定后，手机号验证码与原账号密码都可以登录。已有个人资料、团队权限和主页保持不变。','collab-note'),label('当前账号密码',password),sms.phoneLabel,sms.codeLabel,sms.notice,notice,save);box.append(form);box.showModal();
   try{const options=await call('auth/options');if(!options.sms_enabled){message(notice,'短信认证尚未配置，请联系管理员。',true);sms.send.disabled=save.disabled=true}}catch(e){message(notice,e.message,true);sms.send.disabled=save.disabled=true}
   form.onsubmit=async event=>{event.preventDefault();save.disabled=true;try{const data=sms.payload();if(!data.challenge_id)throw new Error('请先获取验证码。');await call('auth/phone/bind',data);location.reload()}catch(e){message(notice,e.message,true);save.disabled=false}};
 }

 function accountBar(){
   const bar=el('section',undefined,'account-bar');bar.setAttribute('aria-label','账号与工作区');
   const user=el('span',state.user.name+' · @'+state.user.username,'account-name');
   const select=el('select');select.id='account-workspace';select.setAttribute('aria-label','切换知识库');
   state.workspaces.forEach(w=>select.add(new Option((w.kind==='team'?'团队 · ':'')+w.name,w.id)));select.value=state.workspace.id;
   select.addEventListener('change',async()=>{select.disabled=true;try{await call('workspaces/switch',{workspace:select.value});location.replace('/')}catch(e){alert(e.message);select.value=state.workspace.id;select.disabled=false}});
   const logout=button('退出登录',async()=>{if(!confirm('退出当前账号？后台任务仍会继续。'))return;try{await call('auth/logout',{});location.reload()}catch(e){alert(e.message)}});
   bar.append(user,select,el('span','普通用户','account-role'),el('span',state.workspace.kind==='personal'?'个人知识库所有者':roles[state.workspace.role],'account-role'),button('团队与成员',openTeams),button('账号安全',accountSecurity),logout);
   document.querySelector('.app-header').after(bar);
   if(state.workspace.role==='viewer')bar.append(el('span','此知识库只读，可查看、检索和导出。','collab-note'));
   const toolbar=document.querySelector('#tab-kb .kb-toolbar');
   if(toolbar&&state.workspace.role!=='viewer'){const create=button('＋ 新增笔记',createNote);create.id='kb-create';toolbar.prepend(create)}
   if(toolbar){const share=button('复制到团队',shareNotes);share.id='kb-share-team';toolbar.append(share)}
   const restrict=()=>{
     if(!state)return;
     if(state.workspace.role!=='owner'){
       const clear=document.getElementById('kb-clear');if(clear&&!clear.disabled)clear.disabled=true;
     }
     if(state.workspace.role!=='viewer')return;
     document.querySelectorAll('#kb-import-local,#kb-delete-selected,#kb-organize-selected,#kb-research-selected,#pipeline-button,#pipeline-confirm,#login-open,#login-check,#login-finish,#research-generate,#verification-start,.kb-favorite-button,.kb-card .kb-actions button').forEach(n=>{
       if(n.closest('.kb-actions')&&!['编辑','删除','标签'].includes(n.textContent.trim()))return;
       if(!n.disabled)n.disabled=true;
     });
   };
   restrict();new MutationObserver(restrict).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled']});
 }

 async function openTeams(){
   let box=document.getElementById('teams-dialog');if(box)box.remove();box=dialog('teams-dialog','团队与成员');
   const notice=el('p','','collab-message');notice.setAttribute('role','status');
   const columns=el('div',undefined,'collab-columns'),left=el('section'),right=el('section');columns.append(left,right);
   const createForm=el('form'),teamName=input('team-name','例如：算法竞赛研究组');teamName.required=true;teamName.maxLength=60;
   createForm.append(el('h3','创建一个团队'),label('团队名称',teamName),el('button','创建团队'));
   createForm.onsubmit=async e=>{e.preventDefault();const submit=createForm.querySelector('button');submit.disabled=true;try{const data=await call('teams/create',{name:teamName.value});await call('workspaces/switch',{workspace:data.workspace.id});location.reload()}catch(err){message(notice,err.message,true);submit.disabled=false}};
   const join=el('form'),code=input('team-join-code','粘贴一次性邀请码');code.required=true;join.append(el('h3','接受团队邀请'),label('邀请码',code),el('button','加入团队'));
   join.onsubmit=async e=>{e.preventDefault();const submit=join.querySelector('button');submit.disabled=true;try{const data=await call('teams/accept',{code:code.value.trim()});await call('workspaces/switch',{workspace:data.workspace.id});location.reload()}catch(err){message(notice,err.message,true);submit.disabled=false}};
   left.append(createForm,join,el('p','个人资料不会自动公开。可勾选已有笔记“复制到团队”，或切换到团队工作区后新增、导入、采集资料。团队成员看到同一份资料。','collab-note'));
   right.append(el('h3',state.workspace.kind==='team'?state.workspace.name:'当前为个人知识库'));
   box.append(notice,columns);box.showModal();
   if(state.workspace.kind!=='team'){right.append(el('p','创建团队或接受邀请后，可在页面上方切换到团队知识库。','collab-note'));return}
   if(state.workspace.role!=='viewer'){
     const form=el('form'),target=input('team-invite-target','可选，填写被邀请人的账号');target.maxLength=32;
     const role=el('select');role.id='team-invite-role';role.add(new Option('可编辑成员','editor'));role.add(new Option('只读成员','viewer'));
     const result=el('div');result.id='team-invite-result';
     form.append(label('邀请指定账号（留空则持码者可加入）',target),label('加入后的权限',role),el('button','生成邀请码'),result);
     form.onsubmit=async e=>{e.preventDefault();try{const data=await call('teams/invite',{workspace:state.workspace.id,target:target.value.trim(),role:role.value});result.replaceChildren();const info=el('div',undefined,'collab-invite');info.append(el('p','请将邀请码发给对方：'),el('code',data.code),el('p','一次性使用 · 有效至 '+new Date(data.expires*1000).toLocaleString(),'collab-note'),button('复制邀请码',async()=>{try{await navigator.clipboard.writeText(data.code);message(notice,'邀请码已复制。')}catch(err){message(notice,'请选中邀请码手动复制。')}}));result.append(info);message(notice,'邀请码已生成，尚未自动发送。')}catch(err){message(notice,err.message,true)}};
     right.append(form);
   }
   const members=el('ul',undefined,'collab-members');right.append(el('h3','团队成员'),members);
   try{
     const data=await call('teams/members?workspace='+encodeURIComponent(state.workspace.id));
     data.members.forEach(member=>{
       const row=el('li'),name=el('span',member.name+' @'+member.username,'collab-member-name');row.append(name,el('span',roles[member.role],'account-role'));
       if(state.workspace.role==='owner'&&member.role!=='owner'){
         const select=el('select');select.setAttribute('aria-label','修改 '+member.name+' 的权限');select.add(new Option('可编辑','editor'));select.add(new Option('只读','viewer'));select.value=member.role;
         select.onchange=async()=>{try{await call('teams/role',{workspace:state.workspace.id,user_id:member.id,role:select.value});await openTeams()}catch(e){message(notice,e.message,true);select.value=member.role}};
         row.append(select,button('移除',async()=>{if(!confirm('移除 '+member.name+'？对方会立即失去团队访问权限。'))return;try{await call('teams/remove',{workspace:state.workspace.id,user_id:member.id});await openTeams()}catch(e){message(notice,e.message,true)}}),button('转让管理',async()=>{if(!confirm('将团队管理权转让给 '+member.name+'？你将变为可编辑成员。'))return;try{await call('teams/transfer',{workspace:state.workspace.id,user_id:member.id});location.reload()}catch(e){message(notice,e.message,true)}}));
       }
       members.append(row);
     });
     if(state.workspace.role!=='owner')right.append(button('退出该团队',async()=>{if(!confirm('退出团队后将不能再访问共享资料，确定退出？'))return;try{await call('teams/leave',{workspace:state.workspace.id});location.reload()}catch(e){message(notice,e.message,true)}}));
     const history=await call('teams/activity');if(history.items.length){const details=el('details');details.append(el('summary','最近的资料操作'));const list=el('div',undefined,'collab-activity');const labels={'/api/kb/create':'新增笔记','/api/kb/edit':'编辑笔记','/api/kb/delete':'删除笔记','/api/kb/clear':'清空知识库','/api/kb/organize':'整理标签与收藏','/api/local-import/confirm':'确认导入','/api/collection/confirm':'确认采集'};history.items.forEach(item=>list.append(el('p',item.name+' · '+(labels[item.action]||item.action)+' · '+new Date(item.created*1000).toLocaleString())));details.append(list);right.append(details)}
   }catch(e){message(notice,e.message,true)}
 }

 function createNote(){
   let box=document.getElementById('collab-new-note');if(box)box.remove();box=dialog('collab-new-note','新增知识库笔记');const form=el('form');
   const title=input('new-note-title','笔记标题'),category=input('new-note-category','例如：产品经理面经');title.required=category.required=true;title.maxLength=300;category.maxLength=60;
   const body=el('textarea');body.id='new-note-body';body.required=true;body.placeholder='填写正文，支持 Markdown。';const notice=el('p','','collab-message'),save=el('button','保存并建立索引');save.id='new-note-save';
   form.append(label('标题',title),label('分类',category),label('正文',body),notice,save);box.append(form);box.showModal();title.focus();
   form.onsubmit=async event=>{event.preventDefault();save.disabled=true;message(notice,'正在保存并更新检索索引…首次使用可能需要准备本地模型。');try{await call('kb/create',{title:title.value,category:category.value,body:body.value});box.close();if(typeof refreshKbDependents==='function')refreshKbDependents();await loadKnowledgeBase(1);kbMessage('笔记已新增。')}catch(e){message(notice,e.message,true)}finally{save.disabled=false}};
 }

 function shareNotes(){
   const selected=typeof kbSelected==='undefined'?[]:Array.from(kbSelected.values());
   if(!selected.length||selected.length>20){kbMessage('请先勾选1–20篇要分享的笔记。',true);return}
   const targets=state.workspaces.filter(w=>w.kind==='team'&&w.role!=='viewer'&&w.id!==state.workspace.id);
   if(!targets.length){kbMessage('请先创建或加入一个有编辑权限的其他团队，再分享所选笔记。',true);return}
   let box=document.getElementById('team-share-dialog');if(box)box.remove();box=dialog('team-share-dialog','复制所选笔记到团队');
   const form=el('form'),select=el('select');select.id='share-team-target';targets.forEach(w=>select.add(new Option(w.name,w.id)));
   const notice=el('p','','collab-message'),save=el('button','确认复制 '+selected.length+' 篇');save.id='team-share-save';
   form.append(el('p','复制正文与本地配图到团队，并建立检索索引。个人原件保持不变，后续修改互不影响；重复版本会跳过。','collab-note'),label('目标团队',select),notice,save);box.append(form);box.showModal();
   form.onsubmit=async e=>{e.preventDefault();save.disabled=true;message(notice,'正在复制资料并更新团队索引…');try{const data=await call('kb/share',{workspace:select.value,documents:selected});message(notice,data.message);save.remove();form.append(button('完成',()=>box.close()))}catch(err){message(notice,err.message,true);save.disabled=false}};
 }

 document.addEventListener('DOMContentLoaded',async()=>{
   document.body.classList.add('auth-pending');
   try{state=await call('auth/me');document.body.classList.remove('auth-pending');accountBar();readyResolve();document.dispatchEvent(new CustomEvent('zhicui-ready',{detail:{user:state.user,workspace:state.workspace}}))}catch(e){loginScreen()}
 });
 // Safe rendering for shared, user-editable content. Never build inline handlers from note data.
 window.addEventListener('load',()=>{
   window.doSearch=async function(){
     const query=document.getElementById('search-query').value.trim();if(!query)return;
     const target=document.getElementById('search-result');target.replaceChildren(el('p','搜索中…','loading'));
     try{const data=await api('search',{query,top_k:10,method:document.getElementById('search-method').value});target.replaceChildren(el('p','找到 '+data.results.length+' 条结果 · '+data.elapsed_ms+' ms','meta'));if(data.notice)target.append(el('p',data.notice));
       if(!data.results.length)target.append(el('p','未找到相关内容。'));
       data.results.forEach((r,i)=>{const card=el('article',undefined,'card');card.append(el('h4',(i+1)+'. '+(r.title||'未知标题')),el('p',(r.content||'').slice(0,200)),el('p',r.category||'','meta'),button('查看文档',()=>openDoc(r.path)));try{const url=new URL(r.url);if(['http:','https:'].includes(url.protocol)){const link=el('a',' 查看原文 ↗');link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';card.append(link)}}catch(e){}target.append(card)});
     }catch(e){target.replaceChildren(el('p','搜索失败：'+e.message,'error'))}
   };
   window.openDoc=async function(path){const viewer=document.getElementById('doc-viewer'),target=document.getElementById('doc-content');viewer.classList.add('show');document.getElementById('search-result').style.display='none';target.replaceChildren(el('p','加载文档…'));try{const data=await requestJson('/api/doc?path='+encodeURIComponent(path));if(data.error)throw new Error(data.error);renderKbMarkdown(data.content,target)}catch(e){target.replaceChildren(el('p','加载失败：'+e.message,'error'))}};
 });
})();
