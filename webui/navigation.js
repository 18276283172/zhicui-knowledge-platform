/* Group existing feature controls without replacing their event handlers or permissions. */
(()=>{
 'use strict';
 const $=s=>document.querySelector(s),make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text)n.textContent=text;return n};
 const groups=[
  {id:'discover',title:'发现采集',tabs:['home','tasks'],icon:'home',hint:'发现有用的资料，确认后再交给 AI 整理。'},
  {id:'library',title:'我的知识',tabs:['kb','graph','images'],icon:'kb',hint:'管理笔记与收藏，通过图谱和图片探索知识。'},
  {id:'research',title:'AI研究',tabs:['qa','research','vision','verification','evaluation'],icon:'qa',hint:'从资料中提问、研究与核验，随时查看原文依据。'},
  {id:'learn',title:'学习成长',tabs:['goals','learning','interview'],icon:'interview',hint:'规划目标、复习知识，再用模拟面试检验掌握情况。'},
  {id:'community',title:'知识广场',tabs:['community'],icon:'community',hint:'发现公开知识库，与好友分享和交流。'}
 ];
 const titles={home:'搜索与采集',kb:'笔记管理',qa:'溯源问答',images:'图片检索',interview:'模拟面试',learning:'学习卡片'};
 const remembered=new Map();let current='home',nav,primary,secondary,hint;
 function menu(cls,label){const d=make('details','compact-menu '+cls),s=make('summary','',label),panel=make('div','compact-menu-panel');d.append(s,panel);d.addEventListener('toggle',()=>{if(d.open)document.querySelectorAll('.compact-menu[open]').forEach(other=>{if(other!==d)other.open=false})});panel.addEventListener('click',e=>{if(e.target.closest('button')&&!e.target.closest('button').disabled)d.open=false});return {root:d,panel}}
 function sync(){
  if(!nav)return;
  const group=groups.find(g=>g.tabs.includes(current))||groups[0];remembered.set(group.id,current);
  primary.querySelectorAll('button').forEach(b=>{const active=b.dataset.group===group.id;b.classList.toggle('active',active);b.setAttribute('aria-expanded',String(active));if(active)b.setAttribute('aria-current','true');else b.removeAttribute('aria-current')});
  secondary.querySelectorAll('[data-tab]').forEach(b=>{b.hidden=!group.tabs.includes(b.dataset.tab);b.classList.toggle('active',b.dataset.tab===current);if(b.dataset.tab===current)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current')});
  hint.textContent=group.hint;secondary.classList.toggle('single-feature',group.tabs.length===1);
 }
 function collect(){
  nav.querySelectorAll('button[data-tab]').forEach(b=>{
   if(b.parentElement!==secondary)secondary.append(b);
   if(!b.dataset.compactLabel){const icon=b.querySelector('.nav-icon');if(titles[b.dataset.tab]){b.replaceChildren();if(icon)b.append(icon);b.append(document.createTextNode(titles[b.dataset.tab]))}b.dataset.compactLabel='true'}
  });
  groups.forEach(g=>{const button=primary.querySelector('[data-group='+g.id+']');button.hidden=!secondary.querySelector('[data-tab='+g.tabs[0]+']');if(!button.querySelector('.nav-icon')){const icon=secondary.querySelector('[data-tab='+g.icon+'] .nav-icon');if(icon)button.prepend(icon.cloneNode(true))}});
  // Keep a predictable order even when authentication adds community controls later.
  groups.flatMap(g=>g.tabs).forEach(tab=>{const b=secondary.querySelector('[data-tab='+tab+']');if(b&&b!==secondary.lastElementChild)secondary.append(b)});
  sync();
 }
 function setup(){
  nav=$('.app-header nav');nav.classList.add('grouped-nav');
  primary=make('div','primary-navigation');primary.setAttribute('aria-label','功能分组');
  secondary=make('div','secondary-navigation');secondary.id='feature-navigation';secondary.setAttribute('aria-label','当前分组功能');
  hint=make('p','navigation-hint');
  groups.forEach(g=>{const b=make('button','',g.title);b.type='button';b.dataset.group=g.id;b.setAttribute('aria-controls',secondary.id);b.onclick=()=>{const dest=remembered.get(g.id)||g.tabs[0];const target=secondary.querySelector('[data-tab='+dest+']');if(target)target.click()};primary.append(b)});
  nav.append(primary,secondary,hint);collect();
  const previous=window.switchTab;window.switchTab=function(name){previous(name);current=name;sync();document.querySelectorAll('.compact-menu[open]').forEach(d=>d.open=false)};
  setupHome();
 }
 let sidebar=null,drawerButton=null,drawerClose=null;
 function drawer(open){
  if(!sidebar)return;
  const narrow=matchMedia('(max-width:1099px)').matches;
  document.body.classList.toggle('user-drawer-open',open&&narrow);
  sidebar.inert=narrow&&!open;
  sidebar.setAttribute('role',narrow?'dialog':'complementary');
  if(narrow&&open)sidebar.setAttribute('aria-modal','true');else sidebar.removeAttribute('aria-modal');
  drawerButton?.setAttribute('aria-expanded',String(open&&narrow));
  if(narrow&&open)drawerClose.focus();
 }
 function tidyAccount(){
  const bar=$('.account-bar');if(!bar||bar.dataset.compact)return;bar.dataset.compact='true';
  sidebar=make('aside','user-sidebar');sidebar.id='user-sidebar';sidebar.setAttribute('aria-label','个人中心');
  const heading=make('div','sidebar-heading'),headingCopy=make('div');headingCopy.append(make('p','sidebar-kicker','我的知萃'),make('h2','','个人中心'));
  drawerClose=make('button','sidebar-close','×');drawerClose.type='button';drawerClose.setAttribute('aria-label','关闭个人中心');drawerClose.onclick=()=>{drawer(false);drawerButton.focus()};heading.append(headingCopy,drawerClose);
  const user=bar.querySelector('.account-name'),identity=make('button','sidebar-identity'),avatar=make('span','sidebar-avatar'),copy=make('span','sidebar-identity-copy');identity.type='button';identity.setAttribute('aria-label','查看我的个人主页');
  avatar.setAttribute('aria-hidden','true');copy.append(make('small','','已登录'));if(user)copy.append(user);identity.append(avatar,copy);identity.onclick=()=>$('#community-my-profile')?.click();
  const roles=make('div','sidebar-roles');bar.querySelectorAll(':scope > .account-role').forEach(n=>roles.append(n));bar.querySelectorAll(':scope > .collab-note').forEach(n=>{n.classList.add('sidebar-note');roles.append(n)});
  const links=make('div','sidebar-links'),footer=make('div','sidebar-footer');
  const paths={profile:'<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',friends:'<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2m2-15a3 3 0 0 1 0 6m1 3a5 5 0 0 1 3 5"/>',updates:'<path d="M5 16V9a7 7 0 0 1 14 0v7l2 2H3zm5 5h4"/>',team:'<circle cx="8" cy="8" r="3"/><circle cx="17" cy="9" r="2"/><path d="M2 21v-3a6 6 0 0 1 12 0v3m2-6a4 4 0 0 1 6 4v2"/>',security:'<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6zM9 12l2 2 4-4"/>',logout:'<path d="M9 4H4v16h5m5-13 5 5-5 5m-6-5h11"/>'};
  const buttons=Array.from(bar.querySelectorAll(':scope > button'));
  function row(button,kind,target){if(!button)return;const item=make('div','sidebar-item'),icon=make('span','sidebar-item-icon');icon.setAttribute('aria-hidden','true');icon.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'+paths[kind]+'</svg>';item.append(icon,button);target.append(item);button.addEventListener('click',()=>drawer(false))}
  links.append(make('p','sidebar-section-title','我的空间'));
  ['community-my-profile','community-friends','community-updates'].forEach((id,i)=>row(document.getElementById(id),['profile','friends','updates'][i],links));
  links.append(make('p','sidebar-section-title','协作与设置'));
  buttons.filter(b=>!['community-my-profile','community-friends','community-updates'].includes(b.id)&&b.textContent!=='退出登录').forEach(b=>row(b,b.textContent.includes('安全')?'security':'team',links));
  row(buttons.find(b=>b.textContent==='退出登录'),'logout',footer);footer.append(make('p','','每一次积累，都成为自己的知识。'));
  sidebar.append(heading,identity,roles,links,footer);document.body.prepend(sidebar);document.body.classList.add('has-user-sidebar');
  drawerButton=make('button','personal-center-toggle','个人中心');drawerButton.type='button';drawerButton.setAttribute('aria-controls',sidebar.id);drawerButton.setAttribute('aria-expanded','false');drawerButton.onclick=()=>drawer(true);bar.append(drawerButton);
  const backdrop=make('div','user-sidebar-backdrop');backdrop.setAttribute('aria-hidden','true');backdrop.onclick=()=>{drawer(false);drawerButton.focus()};document.body.append(backdrop);
  const breakpoint=matchMedia('(max-width:1099px)');breakpoint.addEventListener('change',()=>drawer(false));drawer(false);
  const label=make('label','workspace-label','当前知识库');label.htmlFor='account-workspace';bar.prepend(label);
 }
 function updateIdentity(){
  const name=$('.user-sidebar .account-name');if(!name)return;
  const formatted=name.textContent.replace(' · @','\n@');if(name.textContent!==formatted)name.textContent=formatted;
  const avatar=$('.sidebar-avatar'),initial=Array.from(formatted.trim())[0]||'萃';if(avatar.textContent!==initial)avatar.textContent=initial;
  sidebar.classList.toggle('has-unread',!!sidebar.querySelector('.has-unread'));drawerButton.classList.toggle('has-unread',sidebar.classList.contains('has-unread'));
 }
 function tidyToolbar(){
  const toolbar=$('.kb-toolbar');if(!toolbar||toolbar.dataset.compact)return;toolbar.dataset.compact='true';
  const more=menu('kb-more-menu','更多操作 ···');
  const keep=new Set(['kb-create','kb-research-selected','kb-export-selected','kb-unselect']);
  toolbar.querySelectorAll(':scope > button').forEach(b=>{if(!keep.has(b.id))more.panel.append(b)});
  toolbar.append(more.root);
 }
 function tidyCommunity(){
  const actions=$('.community-head-actions');if(!actions||actions.dataset.compact)return;actions.dataset.compact='true';
  const more=menu('community-more-menu','我的动态与分享');
  actions.querySelectorAll(':scope > button').forEach(b=>{if(!b.textContent.includes('去选择资料发布'))more.panel.append(b)});actions.prepend(more.root);
 }
 function setupHome(){
  const intro=$('#tab-home .home-intro'),library=$('#tab-home .library-search'),collection=$('#tab-home .collection-block'),aside=$('#tab-home .home-func');
  if(!intro||!library)return;
  const modes=make('div','home-search-modes');modes.setAttribute('aria-label','搜索范围');modes.setAttribute('role','group');
  function change(mode){const local=mode==='local',favorites=$('#favorites-sync');library.hidden=!local;collection.hidden=local;$('#login-panel').hidden=local;if(favorites)favorites.hidden=local||favorites.dataset.personal!=='true';modes.querySelectorAll('button').forEach(b=>{const active=b.dataset.mode===mode;b.classList.toggle('active',active);b.setAttribute('aria-pressed',String(active))})}
  [['discover','小红书收藏与搜索'],['local','检索已有知识']].forEach(([mode,title])=>{const b=make('button','',title);b.type='button';b.dataset.mode=mode;b.onclick=()=>change(mode);modes.append(b)});
  intro.prepend(modes);intro.append(library);change('discover');
  const oldFill=window.setCollectionKeyword;window.setCollectionKeyword=function(word){change('discover');return oldFill(word)};
  const guide=make('section','func-block workspace-guide');guide.innerHTML='<p class="eyebrow">从收藏，到掌握</p><h3>让好资料真正用起来</h3><ol><li><b>01</b><div><strong>发现与筛选</strong><p>同步收藏或搜索预览，勾选要入库的笔记。</p></div></li><li><b>02</b><div><strong>AI 萃取与溯源</strong><p>识别图片、整理内容，回答附原文依据。</p></div></li><li><b>03</b><div><strong>学习与实践</strong><p>制定计划、复习卡片，用模拟面试查漏补缺。</p></div></li></ol>';
  aside.append(guide);
 }
 document.addEventListener('DOMContentLoaded',()=>{
  setup();
  let pending=false;
  const queue=()=>{if(pending)return;pending=true;queueMicrotask(()=>{pending=false;if(Array.from(nav.querySelectorAll('button[data-tab]')).some(b=>b.parentElement!==secondary))collect();tidyAccount();tidyToolbar();tidyCommunity();updateIdentity()})};
  new MutationObserver(queue).observe(document.body,{childList:true,subtree:true});
  document.addEventListener('zhicui-ready',()=>{collect();tidyAccount();tidyToolbar();tidyCommunity();updateIdentity()});
  document.addEventListener('click',e=>document.querySelectorAll('.compact-menu[open]').forEach(d=>{if(!d.contains(e.target))d.open=false}));
  document.addEventListener('keydown',e=>{
   if(document.body.classList.contains('user-drawer-open')&&sidebar&&!document.querySelector('dialog[open]')){
    if(e.key==='Escape'){e.preventDefault();drawer(false);drawerButton.focus();return}
    if(e.key==='Tab'){const items=Array.from(sidebar.querySelectorAll('button:not(:disabled),a[href],input,select,[tabindex="0"]')).filter(n=>n.getClientRects().length);const first=items[0],last=items[items.length-1];if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus()}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus()}}
   }
   if(e.key==='Escape')document.querySelectorAll('.compact-menu[open]').forEach(d=>{d.open=false;d.querySelector('summary').focus()});
  });
 });
})();
