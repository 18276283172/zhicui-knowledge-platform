/* Research jobs use immutable source snapshots; no generation happens on reload. */
var researchFindController=null,researchFindSequence=0,researchFindElapsedTimer=null;
var researchMaterials=[],researchSelected=new Set(),researchBusy=false,researchFinding=false,researchCurrent=null,researchTimer=null,researchViewSequence=0,researchHistorySequence=0;
function researchPost(path,data,signal,timeout){return requestJson(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),signal:signal},timeout)}
function researchMessage(message,error){var el=document.getElementById('research-selection-status');el.textContent=message;el.classList.toggle('error',Boolean(error))}
function updateResearchControls(){
  document.getElementById('research-find').disabled=researchFinding||researchBusy;
  document.getElementById('research-generate').disabled=researchFinding||researchBusy||!researchSelected.size||researchSelected.size>12;
  document.getElementById('research-generate').textContent=researchBusy?'正在生成报告…':'确认资料，一键生成';
  document.getElementById('research-selected-count').textContent='已选 '+researchSelected.size+' / 12 篇';
  document.querySelectorAll('#research-materials input').forEach(function(el){el.disabled=researchBusy||researchFinding});
  if(typeof updateKbSelection==='function')updateKbSelection();
}
function renderResearchMaterials(){
  var box=document.getElementById('research-materials');box.replaceChildren();
  researchMaterials.forEach(function(doc){
    var card=qaElement('div','research-material'),label=qaElement('label','research-material-label'),check=document.createElement('input');check.type='checkbox';check.checked=researchSelected.has(doc.id);check.setAttribute('aria-label','选用 '+doc.title);
    check.onchange=function(){if(check.checked&&researchSelected.size>=12){check.checked=false;researchMessage('最多选 12 篇，可先取消部分资料。',true);return}if(check.checked)researchSelected.add(doc.id);else researchSelected.delete(doc.id);updateResearchControls()};
    var title=qaElement('span','research-material-title',doc.title);label.append(check,title);
    var open=qaElement('button','secondary research-material-open','查看原文');open.type='button';open.onclick=function(){openKbDocument(doc.id)};
    card.append(label,open,qaElement('p','research-material-meta',doc.category||'未分类'));
    if(doc.preview||doc.summary)card.append(qaElement('p','research-material-preview',doc.summary||doc.preview));box.append(card);
  });updateResearchControls();
}
async function findResearchMaterials(){
  if(researchBusy||researchFinding)return;var topic=document.getElementById('research-topic').value.trim();if(!topic){researchMessage('请先填写研究主题。',true);return}
  var sequence=++researchFindSequence,controller=new AbortController(),started=Date.now();researchFindController=controller;
  researchFinding=true;updateResearchControls();document.getElementById('research-stop').hidden=false;researchMessage('正在检索研究资料…');
  researchFindElapsedTimer=setInterval(function(){if(sequence===researchFindSequence)researchMessage('正在检索研究资料…已等待 '+Math.floor((Date.now()-started)/1000)+' 秒，可停止等待后重试。')},1000);
  try{var data=await researchPost('/api/research/preview',{topic:topic,method:document.getElementById('research-method').value},controller.signal,30000);if(sequence!==researchFindSequence)return;researchMaterials=data.documents;researchSelected=new Set(data.documents.slice(0,Math.min(6,data.documents.length)).map(function(doc){return doc.id}));renderResearchMaterials();researchMessage(data.message+(data.graph?' '+data.graph.message:''))}
  catch(e){if(sequence===researchFindSequence)researchMessage(e.name==='AbortError'?'已停止等待查找资料，可更换关键词重试。':'查找失败：'+e.message,e.name!=='AbortError')}
  finally{if(sequence===researchFindSequence){clearInterval(researchFindElapsedTimer);researchFindController=null;researchFinding=false;document.getElementById('research-stop').hidden=true;updateResearchControls()}}
}
function stopResearchFinding(){if(researchFindController)researchFindController.abort()}
async function useKbForResearch(){
  if(kbWorking||kbLoading||kbToolsBusy||researchBusy||researchFinding||!kbSelected.size||kbSelected.size>12)return;
  researchMaterials=Array.from(kbSelected,function(entry){return {id:entry[0],revision:entry[1].revision,title:entry[1].title,category:''}});
  researchSelected=new Set(researchMaterials.map(function(doc){return doc.id}));renderResearchMaterials();researchMessage('已带入知识库中勾选的资料，请填写主题并确认生成。');switchTab('research');document.getElementById('research-topic').focus();
}
async function generateResearchReport(){
  if(researchBusy||researchFinding||!researchSelected.size||researchSelected.size>12)return;
  var topic=document.getElementById('research-topic').value.trim();if(!topic){researchMessage('请先填写研究主题。',true);return}
  researchBusy=true;updateResearchControls();researchMessage('正在核对资料版本并创建报告…');
  try{var job=await researchPost('/api/research/generate',{topic:topic,documents:researchMaterials.filter(function(doc){return researchSelected.has(doc.id)}).map(function(doc){return {id:doc.id,revision:doc.revision}})});researchCurrent=job;researchViewSequence++;rememberResearchJob(job.id);renderResearchJob(job);scheduleResearchPoll(job.id,researchViewSequence);loadResearchHistory();researchMessage('已创建生成任务，可以切换页面，完成后将保存报告。')}
  catch(e){researchBusy=false;researchMessage('无法开始：'+e.message,true);updateResearchControls()}
}
function rememberResearchJob(id){try{if(id)sessionStorage.setItem('research-active-id',id);else sessionStorage.removeItem('research-active-id')}catch(e){}}
function renderResearchJob(job){
  var output=document.getElementById('research-output');output.hidden=false;
  document.getElementById('research-result-title').textContent=job.topic;
  document.getElementById('research-result-meta').textContent=(job.documents||[]).length+' 篇资料 · '+new Date(job.created_at).toLocaleString()+(job.model?' · '+job.model:'');
  var status=document.getElementById('research-job-status'),body=document.getElementById('research-report-body');status.className='';document.getElementById('research-downloads').hidden=job.status!=='completed';
  body.replaceChildren();
  if(job.status==='running'){status.textContent='正在生成研究报告…可切换页面或刷新，任务会在后台继续。';status.className='loading'}
  else if(job.status==='failed'){status.textContent=job.failure_message||'生成失败，请重新选取资料生成。';status.className='error'}
  else{
    status.textContent=job.scope||'';var answer=qaElement('div','answer-box');renderKbMarkdown(job.report_text===undefined?(job.answer||''):job.report_text,answer);body.append(answer);
    if(typeof attachEvidenceCheck==='function')attachEvidenceCheck(job,body);
    (job.report_warnings||job.warnings||[]).forEach(function(message){body.prepend(qaElement('p','qa-source-warning',message))});
  }
}
function scheduleResearchPoll(id,sequence){clearTimeout(researchTimer);researchTimer=setTimeout(function(){pollResearchJob(id,sequence)},1500)}
async function pollResearchJob(id,sequence){
  try{var job=await api('research',{id:id});if(sequence!==researchViewSequence)return;researchCurrent=job;renderResearchJob(job);
    if(job.status==='running'){researchBusy=true;scheduleResearchPoll(id,sequence)}else{researchBusy=false;rememberResearchJob(null);loadResearchHistory()}updateResearchControls();
  }catch(e){if(sequence!==researchViewSequence)return;document.getElementById('research-job-status').textContent='暂时无法获取进度：'+e.message+'；将继续尝试。';researchTimer=setTimeout(function(){pollResearchJob(id,sequence)},5000)}
}
async function openResearchReport(id){
  if(researchBusy&&researchCurrent&&researchCurrent.id!==id){researchMessage('当前报告正在生成，请完成后再查看其他历史报告。',true);return}
  var sequence=++researchViewSequence;clearTimeout(researchTimer);
  try{var job=await api('research',{id:id});if(sequence!==researchViewSequence)return;researchCurrent=job;researchBusy=job.status==='running';renderResearchJob(job);updateResearchControls();if(researchBusy){rememberResearchJob(id);scheduleResearchPoll(id,sequence)}else rememberResearchJob(null)}catch(e){researchMessage('无法打开报告：'+e.message,true)}
}
async function loadResearchHistory(){
  var sequence=++researchHistorySequence;
  try{var data=await api('research');if(sequence!==researchHistorySequence)return;var box=document.getElementById('research-history');box.replaceChildren();
    if(!data.reports.length)box.append(qaElement('p','research-help','还没有报告，选好资料后即可生成。'));
    data.reports.forEach(function(job){var button=qaElement('button','research-history-item');button.type='button';button.append(qaElement('strong','',job.topic),qaElement('span','',({running:'生成中',completed:'已完成',failed:'未完成'}[job.status]||job.status)+' · '+new Date(job.created_at).toLocaleString()));button.onclick=function(){openResearchReport(job.id)};box.append(button)});
    if(data.active_id&&!researchBusy){openResearchReport(data.active_id)}
  }catch(e){if(sequence===researchHistorySequence)document.getElementById('research-history').textContent='无法加载历史：'+e.message}
}
async function exportResearchReport(format){
  if(!researchCurrent||researchCurrent.status!=='completed')return;
  try{var response=await fetch('/api/research/export?id='+encodeURIComponent(researchCurrent.id)+'&format='+format);if(!response.ok){var data=await response.json();throw new Error(data.error||'下载失败')}
    var blob=await response.blob(),disposition=response.headers.get('Content-Disposition')||'',match=disposition.match(/filename\*=UTF-8''([^;]+)/i),name=match?decodeURIComponent(match[1]):'专题研究报告.'+(format==='markdown'?'md':format);
    var url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(url)},30000);
  }catch(e){document.getElementById('research-job-status').textContent='导出失败：'+e.message}
}
function renderGraphEvidence(graph,sources,target){
  if(!graph||!graph.enabled)return;var panel=qaElement('section','graph-evidence');panel.append(qaElement('h3','','图谱辅助检索'),qaElement('p','research-help',graph.message||''));
  if(graph.paths&&graph.paths.length){panel.append(qaElement('p','research-help','下面是实际采用的检索关联。共享关键词或实体不代表观点一致；结论依据仍是引用原文。'));
    graph.paths.forEach(function(path){var row=qaElement('div','graph-evidence-path');path.nodes.forEach(function(node,index){if(index){row.append(qaElement('span','graph-evidence-arrow','→ '+path.relations[index-1]+' →'))}var source=sources.find(function(s){return s.document_id===node.document_id}),chip=qaElement(source?'button':'span','graph-evidence-node '+node.kind,node.label);if(source){chip.type='button';chip.onclick=function(){openQaSource(source)}}row.append(chip)});row.append(qaElement('span','graph-evidence-use',path.cited?'回答已引用':'已作为上下文，回答未引用'));panel.append(row)})
  }target.append(panel);
}
document.addEventListener('DOMContentLoaded',function(){var id;try{id=sessionStorage.getItem('research-active-id')}catch(e){}if(id)openResearchReport(id)});
