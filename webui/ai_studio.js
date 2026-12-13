/* AI practice tools: async jobs, private histories, and locatable KB evidence. */
(()=>{
 'use strict';
 const $=id=>document.getElementById(id),el=(tag,txt,cls)=>{const n=document.createElement(tag);if(txt!==undefined)n.textContent=txt;if(cls)n.className=cls;return n};
 const button=(txt,fn,cls='secondary')=>{const n=el('button',txt,cls);n.type='button';n.onclick=fn;return n};
 let session=null,iv=null,vi=null,materials=[],materialPage=1,materialPages=1;
 const drafts=new Map();let voiceController=null;
 const selected=new Map(),timers={},serials={interview:0,vision:0},opened=new Set();
 let busyIv=false,busyVi=false,previewUrls=[];
 const writable=()=>!!session&&session.workspace.role!=='viewer';
 function message(id,txt,error=false){$(id).textContent=txt;$(id).classList.toggle('ai-error',error)}
 async function api(path,body){return requestJson('/api/'+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)},45000)}
 function markdown(value,target,sources=[]){
   // Model output may contain HTML. Use a text/table/link allowlist; never load model-supplied images.
   target.replaceChildren();if(typeof marked==='undefined'){target.append(el('pre',value));return}
   const template=document.createElement('template');template.innerHTML=marked.parse(String(value));
   template.content.querySelectorAll('script,style,iframe,object,embed,link,meta,form,input,button,img,svg,math').forEach(n=>n.remove());
   const tags=new Set(['P','BR','STRONG','EM','DEL','UL','OL','LI','H1','H2','H3','H4','H5','H6','PRE','CODE','BLOCKQUOTE','HR','TABLE','THEAD','TBODY','TR','TH','TD','A']);
   template.content.querySelectorAll('*').forEach(n=>{if(!tags.has(n.tagName)){n.replaceWith(document.createTextNode(n.textContent));return}Array.from(n.attributes).forEach(a=>{if(!['href','title'].includes(a.name))n.removeAttribute(a.name)});if(n.tagName==='A'){try{const url=new URL(n.getAttribute('href'),location.href);if(!['http:','https:','mailto:'].includes(url.protocol))n.removeAttribute('href')}catch(e){n.removeAttribute('href')}n.rel='noopener noreferrer';n.target='_blank'}});
   target.append(template.content);if(typeof linkQaCitations==='function')linkQaCitations(target,sources);
 }
 function heading(kicker,title,description){return `<div class="ai-heading"><div><p class="eyebrow">${kicker}</p><h2>${title}</h2><p>${description}</p></div><span class="ai-heading-mark" aria-hidden="true">AI<span>知 · 练 · 用</span></span></div>`}
 const interview=el('section',undefined,'tab ai-tab');interview.id='tab-interview';
 interview.innerHTML=heading('AI 面试陪练','把收藏的面经，变成自己的回答','选择资料、接受提问，在每次回答与追问中查漏补缺。')+`
 <div class="ai-layout"><aside><form id="iv-form" class="ai-panel"><h3>设置这场面试</h3>
 <label for="iv-role">目标岗位<input id="iv-role" placeholder="例如：Python 后端开发实习生" maxlength="100" required></label>
 <div class="ai-form-row"><label for="iv-difficulty">练习难度<select id="iv-difficulty"><option>校招基础</option><option>进阶实战</option><option>深入追问</option></select></label><label for="iv-count">主问题数量<input id="iv-count" type="number" min="3" max="8" value="5" required></label></div>
 <label for="iv-mode">作答方式<select id="iv-mode"><option value="text">文字面试</option><option value="voice">语音模拟面试（朗读＋录音）</option></select></label><label class="ai-check" id="iv-auto-read-label" hidden><input id="iv-auto-read" type="checkbox" checked>进入新题时自动朗读</label><p id="iv-voice-help" class="ai-help" hidden>朗读面试题，录音转写，确认文字后提交点评。录音不保存。</p>
 <label class="ai-check"><input id="iv-kb" type="checkbox" checked>根据知识库资料出题</label><label class="ai-check"><input id="iv-followup" type="checkbox" checked>根据回答追加一轮追问</label>
 <div id="iv-materials"><div class="ai-inline"><input id="iv-material-query" placeholder="筛选面经资料" aria-label="筛选面经资料"><button id="iv-find" type="button" class="secondary">查找</button></div>
 <div class="ai-inline"><button id="iv-use-selected" type="button" class="secondary">使用知识库已勾选资料</button><span id="iv-selected-count">已选 0 / 12</span></div><div id="iv-material-list" class="ai-material-list"></div><div class="ai-inline"><button type="button" id="iv-prev" class="secondary">上一页</button><span id="iv-page"></span><button type="button" id="iv-next-page" class="secondary">下一页</button></div></div>
 <p class="ai-help">资料会作为出题和参考回答的依据发送给模型。出题调用一次；每次提交回答再调用一次。评分仅供练习参考。</p><button id="iv-start" type="submit">开始模拟面试</button><p id="iv-notice" role="status"></p></form>
 <section class="ai-panel ai-history"><div class="ai-title-row"><h3>我的练习记录</h3><button id="iv-history-refresh" type="button" class="secondary">刷新</button></div><p class="ai-help">仅本人可见，可继续练习或导出。</p><div id="iv-history"></div></section></aside>
 <main class="ai-panel ai-main"><div class="ai-title-row"><h3>面试现场</h3><button id="iv-current-refresh" type="button" class="secondary" hidden>刷新当前练习</button></div><p id="iv-progress" role="status" aria-live="polite"></p><div id="iv-session"><div class="ai-empty"><span aria-hidden="true">?</span><h3>从一道题，走向真正掌握</h3><p>AI 提问 → 你的回答 → 点评与追问 → 原文讲解</p><p>先填写岗位，选择 1–12 篇资料。也可以关闭知识库，进行通用岗位练习。</p></div></div></main></div>`;
 const vision=el('section',undefined,'tab ai-tab');vision.id='tab-vision';
 vision.innerHTML=heading('图片理解问答','截图里的疑问，直接问出来','解读流程图、分析参数、比较图片，并结合自己的知识库查证。')+`
 <div class="ai-layout"><aside><form id="vi-form" class="ai-panel"><h3>添加图片并提问</h3><label class="ai-upload" for="vi-files"><span aria-hidden="true">＋</span><strong>选择 1–3 张图片</strong><small>JPG / PNG / WebP · 单张 ≤ 6MB · 合计 ≤ 12MB</small><input id="vi-files" type="file" accept="image/jpeg,image/png,image/webp" multiple required></label><div id="vi-previews" class="ai-image-grid"></div>
 <label for="vi-question">想了解什么？<textarea id="vi-question" rows="4" placeholder="例如：解释这张流程图；比较两张参数图的差异" maxlength="1200" required></textarea></label>
 <label for="vi-mode">理解方式<select id="vi-mode"><option value="vision">视觉理解：图片与文字一起分析</option><option value="ocr">文字识别：仅根据 OCR 文字回答</option></select></label><p id="vi-model" class="ai-help"></p>
 <label class="ai-check"><input id="vi-kb" type="checkbox" checked>关联当前知识库</label><label for="vi-query">关联知识关键词（可选）<input id="vi-query" placeholder="如：线程池、产品参数；留空使用问题" maxlength="1200"></label>
 <p id="vi-privacy" class="ai-help">视觉模式会将图片发送给已配置的模型服务。图片会去除元数据并适当缩小，问答记录仅本人可见，可删除。</p><button id="vi-submit" type="submit">分析图片并回答</button><p id="vi-notice" role="status"></p></form>
 <section class="ai-panel ai-history"><div class="ai-title-row"><h3>我的图片问答</h3><button id="vi-history-refresh" type="button" class="secondary">刷新</button></div><div id="vi-history"></div></section></aside>
 <main class="ai-panel ai-main"><div class="ai-title-row"><h3>图片与解答</h3><button id="vi-current-refresh" type="button" class="secondary" hidden>刷新当前问答</button></div><p id="vi-progress" role="status" aria-live="polite"></p><div id="vi-answer"><div class="ai-empty"><span aria-hidden="true">▧</span><h3>让图片也成为可理解的知识</h3><p>上传架构图、学习截图或参数表，说明你的问题。</p><p>回答会区分图片观察、知识库依据和资料不足之处。</p></div></div></main></div>`;
 $('tab-home').after(interview,vision);
 const nav=document.querySelector('nav'),anchor=nav.querySelector('[data-tab="qa"]');
 const icon=(path)=>'<span class="nav-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+path+'</svg></span>';
 const ivNav=button('AI面试陪练',()=>switchTab('interview'),''),viNav=button('图片问答',()=>switchTab('vision'),'');ivNav.dataset.tab='interview';viNav.dataset.tab='vision';
 ivNav.insertAdjacentHTML('afterbegin',icon('<circle cx="9" cy="8" r="4"/><path d="M2 21v-3a6 6 0 0 1 12 0v3m3-14h5m-5 4h5m-5 4h3"/>'));
 viNav.insertAdjacentHTML('afterbegin',icon('<rect x="3" y="3" width="18" height="15" rx="2"/><path d="m3 14 5-5 4 4 4-6 5 7m-7 4-4 4v-4"/>'));
 anchor.after(ivNav,viNav);
 const originalSwitch=window.switchTab;window.switchTab=function(name){if(name!=='interview')window.ZhicuiVoice?.pause();originalSwitch(name);if(['interview','vision'].includes(name)&&session)init(name)};
 document.addEventListener('zhicui-ready',event=>{session=event.detail;if(!writable()){message('iv-notice','当前团队为只读；请切换到个人知识库开始练习。');message('vi-notice','当前团队为只读；请切换到个人知识库提交图片。')};controls()});

 function controls(){
   $('iv-start').disabled=!writable()||busyIv; $('vi-submit').disabled=!writable()||busyVi;
   $('iv-materials').hidden=!$('iv-kb').checked;
   $('vi-query').disabled=!$('vi-kb').checked;
   $('iv-selected-count').textContent='已选 '+selected.size+' / 12';
   $('iv-prev').disabled=materialPage<=1; $('iv-next-page').disabled=materialPage>=materialPages;
 }
 async function init(kind){if(opened.has(kind))return;opened.add(kind);loadHistory(kind);if(kind==='interview')loadMaterials(1);else{try{const data=await api('studio/options');$('vi-model').textContent='视觉模型：'+data.vision_model+' · 文字模型：'+data.text_model;if(!data.vision_enabled){$('vi-mode').value='ocr';$('vi-model').textContent+='；当前未配置视觉能力，先使用文字识别模式。'}}catch(e){message('vi-notice',e.message,true)}}}
 async function loadMaterials(page){
   $('iv-find').disabled=true;try{const data=await api('studio/materials?query='+encodeURIComponent($('iv-material-query').value)+'&page='+page);materials=data.items;materialPage=data.page;materialPages=data.pages;const list=$('iv-material-list');list.replaceChildren();
     materials.forEach(doc=>{const label=el('label',undefined,'ai-material'),check=el('input');check.type='checkbox';check.checked=selected.has(doc.id);check.onchange=()=>{if(check.checked){if(selected.size>=12){check.checked=false;message('iv-notice','最多选择12篇资料。',true);return}selected.set(doc.id,doc)}else selected.delete(doc.id);controls()};const copy=el('span');copy.append(el('strong',doc.title),el('small',doc.category+' · '+doc.summary.slice(0,70)));label.append(check,copy);list.append(label)});
     if(!materials.length)list.append(el('p','没有找到资料，可关闭知识库出题进行通用练习。','ai-help'));$('iv-page').textContent=materialPage+' / '+materialPages;controls();
   }catch(e){message('iv-notice','读取资料失败：'+e.message,true)}finally{$('iv-find').disabled=false}
 }
 $('iv-find').onclick=()=>loadMaterials(1);$('iv-prev').onclick=()=>loadMaterials(materialPage-1);$('iv-next-page').onclick=()=>loadMaterials(materialPage+1);
 $('iv-material-query').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();loadMaterials(1)}};
 $('iv-mode').onchange=()=>{const voice=$('iv-mode').value==='voice';$('iv-auto-read-label').hidden=$('iv-voice-help').hidden=!voice;if(iv)renderInterview()};$('iv-kb').onchange=controls;$('vi-kb').onchange=controls;
 $('iv-use-selected').onclick=()=>{const docs=typeof kbSelected==='undefined'?[]:Array.from(kbSelected.values());if(!docs.length){message('iv-notice','请先到知识库管理勾选资料，再点击此按钮。',true);return}if(docs.length>12){message('iv-notice','面试出题最多选择12篇资料。',true);return}selected.clear();docs.forEach(doc=>selected.set(doc.id,doc));controls();loadMaterials(materialPage);message('iv-notice','已使用知识库勾选的 '+docs.length+' 篇资料。')};

 function stopPolling(kind){clearTimeout(timers[kind]);serials[kind]++}
 async function watch(kind,job){
   stopPolling(kind);const serial=serials[kind],started=Date.now();
   function show(value){if(kind==='interview'){iv=value;renderInterview()}else{vi=value;renderVision()}}
   show(job);if(job.status!=='running'){loadHistory(kind);return}
   let errors=0;
   async function poll(){if(serial!==serials[kind])return;try{const data=await api('studio/jobs?kind='+kind+'&id='+job.id);if(serial!==serials[kind])return;errors=0;show(data);if(data.status!=='running'){loadHistory(kind);return}}catch(e){if(serial!==serials[kind])return;errors++;if(errors>=3){message(kind==='interview'?'iv-progress':'vi-progress','暂时无法读取进度，任务可能仍在后台运行，请点击刷新。',true);return}}
     const prefix=kind==='interview'?'iv':'vi';if(Date.now()-started>180000){message(prefix+'-progress','等待时间较长，请稍后刷新当前记录查看结果。');return}
     $(prefix+'-progress').textContent=(kind==='interview'?(iv.phase==='preparing'?'AI 正在准备面试题…':'AI 正在点评回答…'):(vi.mode==='vision'?'正在理解图片并生成回答…':'正在识别文字并生成回答…'))+' 已等待 '+Math.floor((Date.now()-started)/1000)+' 秒';timers[kind]=setTimeout(poll,1500)}
   timers[kind]=setTimeout(poll,1000);
 }
 async function openJob(kind,id){try{const job=await api('studio/jobs?kind='+kind+'&id='+id);await watch(kind,job)}catch(e){message(kind==='interview'?'iv-notice':'vi-notice',e.message,true)}}
 async function loadHistory(kind){const target=$(kind==='interview'?'iv-history':'vi-history');try{const data=await api('studio/jobs?kind='+kind);target.replaceChildren();if(!data.items.length)target.append(el('p','还没有记录，从第一次尝试开始。','ai-help'));data.items.forEach(item=>{const row=el('article',undefined,'ai-history-item'),open=button(item.title,()=>openJob(kind,item.id),'ai-history-open');const states={running:'处理中',ready:'可继续',completed:'已完成',failed:'未完成'};row.append(open,el('small',(states[item.status]||item.status)+' · '+new Date(item.updated_at).toLocaleString()));const del=button('删除',async()=>{if(!confirm('删除这条记录及上传图片？此操作无法撤销。'))return;try{await api('studio/delete',{kind,id:item.id});if(kind==='interview'&&iv?.id===item.id){stopPolling(kind);iv=null;renderInterview()}if(kind==='vision'&&vi?.id===item.id){stopPolling(kind);vi=null;renderVision()}loadHistory(kind)}catch(e){message(kind==='interview'?'iv-notice':'vi-notice',e.message,true)}});del.disabled=!writable()||item.status==='running';row.append(del);target.append(row)})}catch(e){target.replaceChildren(el('p',e.message,'ai-error'))}}
 $('iv-history-refresh').onclick=()=>loadHistory('interview');$('vi-history-refresh').onclick=()=>loadHistory('vision');
 $('iv-current-refresh').onclick=()=>iv&&openJob('interview',iv.id);$('vi-current-refresh').onclick=()=>vi&&openJob('vision',vi.id);
 function sourcesPanel(sources){const panel=el('details',undefined,'ai-sources');panel.append(el('summary','知识库参考片段（'+sources.length+'）'));sources.forEach(source=>panel.append(qaSourceCard(source)));return panel}
 function scoreCards(scores){const box=el('div',undefined,'ai-scores');[['accuracy','准确性'],['logic','逻辑性'],['coverage','覆盖度']].forEach(([key,label])=>{const item=el('div',undefined,'ai-score');item.append(el('strong',scores[key]===null?'—':String(scores[key])+' / 5'),el('span',label));const meter=el('progress');meter.max=5;meter.value=scores[key]||0;meter.setAttribute('aria-label',label);item.append(meter);box.append(item)});return box}
 function bulletList(title,values){const box=el('section',undefined,'ai-feedback-section');box.append(el('h4',title));const list=el('ul');values.forEach(value=>list.append(el('li',value)));if(!values.length)list.append(el('li','本次未列出。'));box.append(list);return box}
 function exportButton(kind,id){return button('导出 Markdown',()=>{location.href='/api/studio/export?kind='+kind+'&id='+id})}

 $('iv-form').onsubmit=async event=>{event.preventDefault();if(busyIv||!writable())return;if($('iv-kb').checked&&!selected.size){message('iv-notice','请先选择1–12篇资料，或关闭知识库出题。',true);return}busyIv=true;controls();message('iv-notice','正在创建面试…');try{const job=await api('interview/start',{role:$('iv-role').value,difficulty:$('iv-difficulty').value,count:Number($('iv-count').value),use_kb:$('iv-kb').checked,followup:$('iv-followup').checked,documents:Array.from(selected.values()).map(({id,revision})=>({id,revision}))});await watch('interview',job);message('iv-notice','练习已创建，可切换页面，稍后从记录继续。')}catch(e){busyIv=!!iv&&iv.status==='running';message('iv-notice',e.message,true);controls()}};
 function renderInterview(){
   window.ZhicuiVoice?.dispose();voiceController=null;const root=$('iv-session');root.replaceChildren();$('iv-current-refresh').hidden=!iv;
   if(!iv){busyIv=false;controls();$('iv-progress').textContent='';root.append(el('p','选择左侧岗位与资料，开始新的练习。','ai-help'));return}
   busyIv=iv.status==='running';controls();$('iv-progress').textContent=iv.error||(busyIv?'AI 正在处理，请稍候…':iv.status==='completed'?'本次练习已结束。':'');$('iv-progress').classList.toggle('ai-error',!!iv.error);
   root.append(el('p',iv.scope,'ai-help'));
   if(iv.status==='failed'){root.append(el('p','可修改左侧设置后重新开始。','ai-help'));return}
   if(iv.report?.voice_rounds)root.append(el('p','语音练习 '+iv.report.voice_rounds+' 轮 · 合计录音 '+Math.round(iv.report.voice_seconds)+' 秒。AI 评分依据为确认后的回答文字，录音未保存。','voice-round-summary'));
   if(iv.report){root.append(el('h3','本次面试复盘'),el('p','完成 '+iv.report.main_answered+' 道主问题，共回答 '+iv.report.answered+' 轮。','ai-help'),scoreCards(iv.report.scores),bulletList('接下来重点复习',iv.report.gaps),bulletList('练习建议',iv.report.suggestions),exportButton('interview',iv.id))}
   if(iv.sources.length&&iv.rounds.some(r=>r.evaluation?.gaps?.length)){const learn=button('把薄弱点生成复习卡片',()=>window.ZhicuiLearning?.fromInterview(iv.id,iv.title));learn.disabled=!writable()||busyIv;root.append(learn)}
   iv.rounds.forEach((round,index)=>{
     const card=el('article',undefined,'ai-round');card.append(el('span',(round.is_followup?'追问':'主问题 '+round.main_index)+' · 第 '+round.index+' 轮','ai-pill'),el('h3',round.question),el('p','考察点：'+round.focus,'ai-help'));
     if(round.delivery)card.append(el('p','语音作答 · '+round.delivery.seconds+' 秒'+(round.delivery.edited?' · 转写后经过编辑':' · 已确认转写文字'),'voice-round-summary'));
     if(round.answer){const details=el('details');details.append(el('summary','我的回答'),el('p',round.answer,'ai-user-answer'));card.append(details)}
     if(round.evaluation){const evaluation=round.evaluation;card.append(scoreCards(evaluation.scores));const pair=el('div',undefined,'ai-feedback-grid');pair.append(bulletList('回答亮点',evaluation.strengths),bulletList('可补充的知识点',evaluation.gaps));card.append(pair,el('p',evaluation.suggestion,'ai-suggestion'));const reference=el('details');reference.append(el('summary','参考回答与原文依据'));const body=el('div',undefined,'answer-box');markdown(evaluation.reference_answer,body,iv.sources);reference.append(body);card.append(reference);if(evaluation.warning)card.append(el('p',evaluation.warning,'ai-warning'));if(evaluation.citations?.unknown_ids?.length)card.append(el('p','参考回答含无法核对的引用编号，请查看实际来源片段。','ai-error'))}
     if(index===iv.rounds.length-1&&iv.status==='ready'&&iv.phase==='question'&&writable()){
       const form=el('form'),label=el('label','你的回答'),answer=el('textarea');answer.id='iv-answer';const draftKey=iv.id+'/'+iv.version;answer.value=drafts.get(draftKey)??round.draft_answer??'';answer.addEventListener('input',()=>drafts.set(draftKey,answer.value));answer.rows=7;answer.maxLength=6000;answer.required=true;answer.placeholder='试着像真实面试一样组织回答：先说结论，再讲原理与例子。';label.htmlFor='iv-answer';const submit=el('button','提交回答并点评');submit.type='submit';submit.id='iv-answer-submit';form.append(label,answer,el('p','提交后由 AI 点评；本轮完成前不会重复发起请求。','ai-help'),submit);form.onsubmit=async event=>{event.preventDefault();submit.disabled=true;const draft=answer.value,delivery=voiceController?.summary();try{const job=await api('interview/answer',{id:iv.id,version:iv.version,answer:draft,...(delivery?{delivery}:{})});drafts.delete(draftKey);await watch('interview',job)}catch(e){message('iv-progress',e.message,true);submit.disabled=false}};card.append(form);if($('iv-mode').value==='voice'&&window.ZhicuiVoice)voiceController=window.ZhicuiVoice.mount({form,answer,submit,question:round.question,key:draftKey,interviewId:iv.id,version:iv.version,autoRead:$('iv-auto-read').checked,initialDelivery:round.delivery});
     }
     root.append(card);
   });
   if(iv.status==='ready'&&writable()){
     const actions=el('div',undefined,'ai-inline');if(iv.phase==='review'){const next=button('继续下一题 / 追问',()=>advance(false),'');next.id='iv-next';actions.append(next)}const finish=button('结束并生成复习清单',()=>{if(confirm('结束本次练习并查看复盘？'))advance(true)});finish.id='iv-finish';actions.append(finish);root.append(actions)
   }
   if(iv.sources.length)root.append(sourcesPanel(iv.sources));
 }
 async function advance(finish){const buttons=$('iv-session').querySelectorAll('button');buttons.forEach(b=>b.disabled=true);try{await watch('interview',await api('interview/'+(finish?'finish':'next'),{id:iv.id,version:iv.version}))}catch(e){renderInterview();message('iv-progress',e.message,true)}}

 $('vi-files').onchange=()=>{
   previewUrls.forEach(URL.revokeObjectURL);previewUrls=[];const root=$('vi-previews');root.replaceChildren();const files=Array.from($('vi-files').files);
   if(files.length>3||files.some(f=>f.size>6*1024*1024)||files.reduce((n,f)=>n+f.size,0)>12*1024*1024){$('vi-files').value='';message('vi-notice','请选择最多3张图片，单张≤6MB，合计≤12MB。',true);return}
   files.forEach((file,index)=>{const img=el('img');img.src=URL.createObjectURL(file);previewUrls.push(img.src);img.alt='待上传图片 '+(index+1);root.append(img)});message('vi-notice',files.length?'已选择 '+files.length+' 张图片。':'')
 };
 $('vi-mode').onchange=()=>{$('vi-privacy').textContent=$('vi-mode').value==='vision'?'视觉模式会将图片发送给已配置的模型服务。图片会去除元数据并适当缩小，记录仅本人可见，可删除。':'文字模式在本地识别图片文字，再将识别文字与问题发送给文本模型；不能理解非文字图形。'};
 function readFile(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onerror=()=>reject(new Error('读取图片失败。'));reader.onload=()=>resolve({name:file.name,data:String(reader.result).split(',')[1]});reader.readAsDataURL(file)})}
 $('vi-form').onsubmit=async event=>{event.preventDefault();if(busyVi||!writable())return;busyVi=true;controls();message('vi-notice','正在读取图片…');try{const files=await Promise.all(Array.from($('vi-files').files).map(readFile));const job=await api('vision/start',{question:$('vi-question').value,knowledge_query:$('vi-query').value,use_kb:$('vi-kb').checked,mode:$('vi-mode').value,files});await watch('vision',job);message('vi-notice','任务已创建，结果会自动显示。')}catch(e){busyVi=!!vi&&vi.status==='running';message('vi-notice',e.message,true);controls()}};
 function renderVision(){const root=$('vi-answer');root.replaceChildren();$('vi-current-refresh').hidden=!vi;if(!vi){busyVi=false;controls();$('vi-progress').textContent='';root.append(el('p','上传图片后，解答将在这里显示。','ai-help'));return}
   busyVi=vi.status==='running';controls();$('vi-progress').textContent=vi.error||(busyVi?'正在处理图片，请稍候…':vi.status==='completed'?'分析完成。':'');$('vi-progress').classList.toggle('ai-error',!!vi.error);
   root.append(el('h3',vi.question),el('p',vi.scope,'ai-help'));const gallery=el('div',undefined,'ai-image-grid');vi.images.forEach(meta=>{const figure=el('figure'),img=el('img');img.src='/api/studio/image?id='+vi.id+'&index='+meta.index;img.alt='图'+meta.index+'：'+meta.name;const expand=el('a');expand.href=img.src;expand.target='_blank';expand.rel='noopener';expand.append(img);figure.append(expand,el('figcaption','图'+meta.index+' · '+meta.name));gallery.append(figure)});root.append(gallery);
   if(vi.description)root.append(el('p',vi.description,'ai-image-description'));
   if(vi.answer){const body=el('div',undefined,'answer-box');body.id='vi-answer-text';markdown(vi.answer,body,vi.sources);root.append(body,exportButton('vision',vi.id))}
   vi.warnings?.forEach(warning=>root.append(el('p',warning,'ai-warning')));
   if(vi.ocr_text){const details=el('details');details.append(el('summary','查看识别文字'),el('pre',vi.ocr_text,'ai-ocr-text'));root.append(details)}
   if(vi.sources.length)root.append(sourcesPanel(vi.sources));
 }
 window.ZhicuiInterview={fromPlan(goal,sources){selected.clear();sources.forEach(s=>selected.set(s.document_id,{id:s.document_id,revision:s.revision,title:s.title}));$('iv-role').value=goal.slice(0,100);$('iv-kb').checked=!!sources.length;switchTab('interview');loadMaterials(1);controls();message('iv-notice','已填入目标和资料，请确认岗位与设置后开始面试。')}};
 controls();
})();
