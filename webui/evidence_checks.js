/* Server-issued contexts prevent client-invented evidence from entering a check. */
var verificationContext=null,verificationJob=null,verificationBusy=false,verificationTimer=null,verificationSequence=0,verificationHistorySequence=0;
var verificationLabels={supported:'找到支持片段',contradicted:'存在反对片段',disputed:'存在观点分歧',conditional:'需核对适用条件',insufficient:'证据不足'};
function verificationMessage(text,error){var box=document.getElementById('verification-message');box.textContent=text;box.className=error?'error':'research-help'}
function verificationRemember(id){try{if(id)sessionStorage.setItem('evidence-active-id',id);else sessionStorage.removeItem('evidence-active-id')}catch(e){}}
function verificationControls(){document.getElementById('verification-start').disabled=verificationBusy||!verificationContext;document.getElementById('verification-start').textContent=verificationBusy?'核验进行中…':(verificationJob&&verificationJob.status==='completed'?'重新核验（调用模型）':'开始核验');document.getElementById('verification-related').disabled=verificationBusy}
function attachEvidenceCheck(data,target){
  var reference=data.verification_context?{context_id:data.verification_context}:(data.id&&data.status==='completed'&&data.documents?{report_id:data.id}:null);
  if(!reference)return;var bar=qaElement('div','verification-entry'),text=qaElement('div');text.append(qaElement('strong','','这些原文是否支持结论？'),qaElement('p','research-help',reference.report_id?'核验完成后，报告导出将附带最近一次成功的核验结果。':'逐条核对主要结论，并可检索反对意见和适用条件。'));
  var button=qaElement('button','secondary verification-entry-button','核验证据与观点');button.type='button';button.onclick=function(){openEvidenceContext(reference)};bar.append(text,button);target.append(bar);
}
function renderVerificationContext(context){
  verificationContext=context;document.getElementById('verification-empty').hidden=true;document.getElementById('verification-context').hidden=false;
  document.getElementById('verification-title').textContent=context.title;
  document.getElementById('verification-context-meta').textContent=(context.kind==='report'?'专题报告':'问答')+' · '+context.sources.length+' 个原始片段 · 保存原回答版本';
  var original=document.getElementById('verification-original');renderKbMarkdown(context.answer,original);linkQaCitations(original,context.sources);verificationControls();
}
async function openEvidenceContext(reference){
  if(verificationBusy){switchTab('verification');verificationMessage('已有核验进行中，完成后可切换待核验内容。',true);return}
  switchTab('verification');window.scrollTo({top:0,behavior:'instant'});var sequence=++verificationSequence;clearTimeout(verificationTimer);verificationMessage('正在打开回答与引用快照…');
  try{var context=await researchPost('/api/evidence/context',reference);if(sequence!==verificationSequence)return;verificationJob=null;renderVerificationContext(context);document.getElementById('verification-results').hidden=true;verificationMessage('请确认检索范围后开始核验。');if(context.latest_job_id)await openEvidenceJob(context.latest_job_id,false);else if(context.active_id)await openEvidenceJob(context.active_id,false)}
  catch(e){if(sequence===verificationSequence)verificationMessage('无法打开核验：'+e.message,true)}
}
async function startEvidenceCheck(){
  if(verificationBusy||!verificationContext)return;verificationBusy=true;verificationControls();verificationMessage('正在创建核验任务…');
  try{var job=await researchPost('/api/evidence/start',{context_id:verificationContext.id,include_related:document.getElementById('verification-related').checked});verificationJob=job;var sequence=++verificationSequence;verificationRemember(job.id);renderEvidenceJob(job);scheduleEvidencePoll(job.id,sequence);loadEvidenceHistory();verificationMessage('可以切换页面或刷新，服务运行期间任务会继续。')}
  catch(e){verificationBusy=false;verificationControls();verificationMessage('无法开始核验：'+e.message,true)}
}
function evidenceSourceCard(evidence,sources){
  var source=sources.find(function(s){return s.citation_id===evidence.source_id}),card=qaElement('article','verification-evidence '+evidence.stance);
  card.append(qaElement('span','verification-stance',({support:'支持片段',contradict:'反对片段',conditional:'适用条件'}[evidence.stance]||'')));
  card.append(qaElement('blockquote','',evidence.quote),qaElement('p','verification-reason',evidence.rationale));
  if(evidence.conditions)card.append(qaElement('p','verification-condition','原文适用条件：'+evidence.conditions));
  if(source){var footer=qaElement('div','verification-evidence-footer'),button=qaElement('button','qa-source-open');button.type='button';button.textContent='核验片段 V'+source.citation_id+' · '+source.title+' · 查看原文';button.onclick=function(){openQaSource(source)};footer.append(button,qaElement('span','research-help',source.origin==='supplemental'?'知识库补充片段':'原回答引用片段'));card.append(footer)}
  return card;
}
function renderEvidenceJob(job){
  document.getElementById('verification-results').hidden=false;document.getElementById('verification-exports').hidden=job.status!=='completed';
  var progress=document.getElementById('verification-progress'),box=document.getElementById('verification-result-content');box.replaceChildren();progress.className='research-help';
  if(job.status==='running'){progress.textContent=job.phase+'… 刷新页面可以继续查看进度。';progress.className='loading';return}
  if(job.status==='failed'){progress.textContent=job.failure_message;progress.className='error';return}
  progress.textContent=job.claims.length+' 条主要结论 · '+job.sources.length+' 个候选片段 · '+new Date(job.completed_at).toLocaleString();
  box.append(qaElement('p','verification-scope',job.scope));
  var stats=qaElement('div','verification-stats');Object.keys(verificationLabels).forEach(function(status){var button=qaElement('button','verification-stat '+status);button.type='button';button.append(qaElement('strong','',String(job.summary[status]||0)),qaElement('span','',verificationLabels[status]));button.onclick=function(){var select=document.getElementById('verification-filter');select.value=status;filterEvidenceClaims()};stats.append(button)});box.append(stats);
  (job.warnings||[]).forEach(function(message){box.append(qaElement('p','qa-source-warning',message))});
  var controls=qaElement('div','verification-filter-row'),label=qaElement('label','','筛选结论');label.htmlFor='verification-filter';var select=document.createElement('select');select.id='verification-filter';select.append(new Option('全部结论','all'));Object.keys(verificationLabels).forEach(function(status){select.append(new Option(verificationLabels[status],status))});select.onchange=filterEvidenceClaims;controls.append(label,select);box.append(controls);
  var list=qaElement('div','verification-claims');job.claims.forEach(function(claim,index){
    var card=qaElement('article','verification-claim');card.dataset.status=claim.status;card.id='verification-'+claim.id;
    var head=qaElement('div','verification-claim-head');head.append(qaElement('h4','','结论 '+(index+1)),qaElement('span','verification-status '+claim.status,claim.label));card.append(head,qaElement('blockquote','verification-claim-text',claim.text));
    if(claim.analysis)card.append(qaElement('p','verification-analysis','AI 分析：'+claim.analysis));
    if(!claim.original_citation_ids.length)card.append(qaElement('p','qa-source-warning','原回答的这条结论没有有效编号引用。'));
    if(claim.unknown_citation_ids.length)card.append(qaElement('p','qa-source-warning','原引用包含无法核对的编号：'+claim.unknown_citation_ids.map(function(id){return '['+id+']'}).join('、')));
    if(claim.unsupported_citation_ids.length)card.append(qaElement('p','qa-source-warning','原引用未在本次核验中支持该结论：'+claim.unsupported_citation_ids.map(function(id){return '['+id+']'}).join('、')));
    if(claim.evidence.length){var grid=qaElement('div','verification-evidence-grid');claim.evidence.forEach(function(evidence){grid.append(evidenceSourceCard(evidence,job.sources))});card.append(grid)}else card.append(qaElement('p','research-help','未找到可采用的支持或反对片段，请补充资料或人工核对。'));
    if(claim.supporting_documents)card.append(qaElement('p','research-help','支持片段来自 '+claim.supporting_documents+' 篇资料；同一篇的多个片段仅计一次。'));
    list.append(card);
  });list.append(qaElement('p','research-help verification-no-match','此筛选下没有结论。'));box.append(list);filterEvidenceClaims();
  if(job.comparisons.length){var comparison=qaElement('section','verification-comparisons');comparison.append(qaElement('h3','','观点对照'),qaElement('p','research-help','以下为 AI 识别的待核对差异。请结合对象、时间和适用条件阅读原文。'));
    job.comparisons.forEach(function(pair){var panel=qaElement('article','verification-comparison');panel.append(qaElement('h4','',pair.kind+' · '+pair.claim_id.replace('c','结论 ')),qaElement('p','verification-analysis',pair.analysis));var grid=qaElement('div','verification-evidence-grid');grid.append(evidenceSourceCard(pair.left,job.sources),evidenceSourceCard(pair.right,job.sources));panel.append(grid);comparison.append(panel)});box.append(comparison)}
}
function filterEvidenceClaims(){var select=document.getElementById('verification-filter');if(!select)return;var visible=0;document.querySelectorAll('.verification-claim').forEach(function(card){card.hidden=select.value!=='all'&&card.dataset.status!==select.value;if(!card.hidden)visible++});var empty=document.querySelector('.verification-no-match');if(empty)empty.hidden=visible>0}
function scheduleEvidencePoll(id,sequence){clearTimeout(verificationTimer);verificationTimer=setTimeout(function(){pollEvidenceJob(id,sequence)},1200)}
async function pollEvidenceJob(id,sequence){
  try{var job=await api('evidence',{id:id});if(sequence!==verificationSequence)return;verificationJob=job;renderEvidenceJob(job);
    if(job.status==='running')scheduleEvidencePoll(id,sequence);else{verificationBusy=false;verificationRemember(null);verificationControls();loadEvidenceHistory();verificationMessage(job.status==='completed'?(job.persisted===false?'核验已完成但未保存，请先导出备份。':'核验已保存，可打开原文核对或导出。'):'可检查配置后手动重新核验。',job.status==='failed'||job.persisted===false)}
  }catch(e){if(sequence!==verificationSequence)return;document.getElementById('verification-progress').textContent='暂时无法读取进度：'+e.message+'；稍后继续尝试。';verificationTimer=setTimeout(function(){pollEvidenceJob(id,sequence)},5000)}
}
async function openEvidenceJob(id,navigate){
  if(verificationBusy&&verificationJob&&verificationJob.id!==id){verificationMessage('已有核验进行中，请完成后查看其他历史。',true);return}
  if(navigate!==false)switchTab('verification');var sequence=++verificationSequence;clearTimeout(verificationTimer);
  try{var job=await api('evidence',{id:id});if(sequence!==verificationSequence)return;verificationJob=job;verificationBusy=job.status==='running';
    renderVerificationContext({id:job.context_id,kind:job.kind,title:job.title,answer:job.answer,sources:job.sources.filter(function(s){return s.origin==='original'})});document.getElementById('verification-related').checked=job.include_related;renderEvidenceJob(job);verificationControls();
    if(verificationBusy){verificationRemember(id);scheduleEvidencePoll(id,sequence)}else verificationRemember(null);
  }catch(e){if(sequence===verificationSequence)verificationMessage('无法打开核验记录：'+e.message,true)}
}
async function loadEvidenceHistory(){
  var sequence=++verificationHistorySequence;
  try{var data=await api('evidence');if(sequence!==verificationHistorySequence)return;var box=document.getElementById('verification-history');box.replaceChildren();
    if(!data.checks.length)box.append(qaElement('p','research-help','还没有核验记录。'));
    data.checks.forEach(function(job){var button=qaElement('button','research-history-item verification-history-item');button.type='button';button.append(qaElement('strong','',job.title),qaElement('span','',(job.kind==='report'?'报告':'问答')+' · '+({running:'核验中',completed:'已完成',failed:'未完成'}[job.status]||job.status)+' · '+new Date(job.created_at).toLocaleString()));button.onclick=function(){openEvidenceJob(job.id)};box.append(button)});
    if(data.active_id&&!verificationBusy)openEvidenceJob(data.active_id,false);
  }catch(e){if(sequence===verificationHistorySequence)document.getElementById('verification-history').textContent='无法加载历史：'+e.message}
}
async function exportEvidenceCheck(format){
  if(!verificationJob||verificationJob.status!=='completed')return;
  try{var response=await fetch('/api/evidence/export?id='+encodeURIComponent(verificationJob.id)+'&format='+format);if(!response.ok){var data=await response.json();throw new Error(data.error||'导出失败')}
    var blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='证据核验-'+verificationJob.id.slice(0,8)+(format==='json'?'.json':'.md');document.body.append(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(url)},30000);
  }catch(e){verificationMessage('导出失败：'+e.message,true)}
}
document.addEventListener('DOMContentLoaded',function(){var id;try{id=sessionStorage.getItem('evidence-active-id')}catch(e){}if(id)openEvidenceJob(id,false)});
