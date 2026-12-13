/* Selected files stay in a preview until the user confirms an import. */
var localImportSession=null,localImportTimer=null,localImportBusy=false,localImportOwnsKbBusy=false,localImportSequence=0;
function liElement(tag,className,text){var el=document.createElement(tag);if(className)el.className=className;if(text!==undefined)el.textContent=text;return el}
function localOriginalLink(doc){var link=liElement('a','local-original-link','下载原始资料');link.href='/api/local-import/original?id='+encodeURIComponent(doc.id||doc.document_id);link.setAttribute('download','');return link}
function liPost(action,body,timeout){return requestJson('/api/local-import/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)},timeout||60000)}
function localImportDialog(){
  var dialog=document.getElementById('local-import-dialog');if(dialog)return dialog;
  dialog=liElement('dialog','local-import-dialog');dialog.id='local-import-dialog';dialog.setAttribute('aria-labelledby','local-import-heading');
  // All interpolated filenames, excerpts and errors are inserted as text nodes below.
  dialog.innerHTML='<div class="li-header"><div><h2 id="local-import-heading">导入本地资料</h2><p>先预览、再确认，加入你的知识库</p></div><button type="button" class="secondary" id="li-close">关闭</button></div><div class="li-scroll"><div id="li-upload"><label class="li-dropzone" id="li-dropzone" for="li-files"><strong>选择文件，或拖放到这里</strong><span>TXT · Markdown · Word (.docx) · 文字型 PDF</span><span>每批最多 10 个文件，单个 5 MB，合计 20 MB</span><input id="li-files" type="file" multiple accept=".txt,.md,.markdown,.docx,.pdf" aria-label="选择本地资料"></label><p class="li-help">保留原文件，只提取文字；扫描 PDF 请先转为可复制文字的文件。</p></div><p id="li-message" role="status" aria-live="polite"></p><div id="li-progress" hidden><progress id="li-progress-bar"></progress><span id="li-progress-text"></span></div><div id="li-options" hidden><label for="li-category">统一分类</label><input id="li-category" value="本地资料" maxlength="60" list="kb-category-options"><button type="button" class="secondary" id="li-apply-category">应用到所选</button><label for="li-tags">自定义标签</label><input id="li-tags" placeholder="选填，例如：学习资料，待整理"></div><div id="li-items"></div><div id="li-results"></div></div><div class="li-footer"><span id="li-selection-count"></span><div><button type="button" class="secondary" id="li-discard">取消预览</button><button type="button" class="secondary" id="li-reconnect" hidden>重新检查进度</button><button type="button" id="li-confirm" disabled>确认入库</button></div></div>';
  document.body.append(dialog);document.getElementById('li-close').onclick=function(){dialog.close();if(localImportSession&&localImportSession.state==='importing')kbMessage('本地资料正在后台导入，点击“本地资料导入”可查看进度。',false)};
  document.getElementById('li-files').onchange=function(){previewLocalFiles(this.files)};
  var drop=document.getElementById('li-dropzone');drop.ondragover=function(e){e.preventDefault();if(!localImportBusy)drop.classList.add('is-dragging')};drop.ondragleave=function(){drop.classList.remove('is-dragging')};drop.ondrop=function(e){e.preventDefault();drop.classList.remove('is-dragging');previewLocalFiles(e.dataTransfer.files)};
  document.getElementById('li-apply-category').onclick=function(){var category=document.getElementById('li-category').value;dialog.querySelectorAll('.li-file-check:checked').forEach(function(check){check.closest('.li-file').querySelector('.li-file-category').value=category})};
  document.getElementById('li-confirm').onclick=confirmLocalImport;document.getElementById('li-discard').onclick=discardLocalImport;document.getElementById('li-reconnect').onclick=function(){pollLocalImport()};return dialog;
}
function liMessage(message,error){var el=document.getElementById('li-message');el.textContent=message;el.className=error?'li-error':''}
function liRemember(id){if(id)sessionStorage.setItem('local-import-id',id);else sessionStorage.removeItem('local-import-id')}
function openLocalImport(){if((kbWorking&&!localImportOwnsKbBusy)||kbToolsBusy){kbMessage('请先完成当前知识库操作。',true);return}var dialog=localImportDialog();if(!dialog.open)dialog.showModal();if(localImportSession){renderLocalImport(localImportSession,false)}else liMessage('选择资料后可预览正文，此时不会写入知识库。',false)}
function liSelection(){var session=localImportSession;return Array.from(document.querySelectorAll('.li-file-check:checked')).map(function(check){var card=check.closest('.li-file');return {id:check.dataset.id,title:card.querySelector('.li-file-title').value.trim(),category:card.querySelector('.li-file-category').value.trim(),tags:document.getElementById('li-tags').value.split(/[,，;；\n]+/).map(function(t){return t.trim()}).filter(Boolean)}})}
function updateLocalImportSelection(){var count=document.querySelectorAll('.li-file-check:checked').length,state=localImportSession&&localImportSession.state;document.getElementById('li-selection-count').textContent=count?'已选择 '+count+' 篇资料':'';document.getElementById('li-confirm').disabled=localImportBusy||!count||!['preview','failed'].includes(state);document.getElementById('li-confirm').textContent=state==='failed'?'重试所选入库':'确认入库';document.getElementById('li-discard').disabled=localImportBusy||state==='importing'||!localImportSession}
function renderLocalImport(session,rebuild){
  localImportSession=session;liRemember(session.id);localImportDialog();liMessage(session.failure_message||session.message,session.state==='failed');
  var importing=session.state==='importing',editable=['preview','failed'].includes(session.state);
  document.getElementById('li-upload').hidden=importing;document.getElementById('li-files').disabled=localImportBusy||importing;document.getElementById('li-options').hidden=!editable;
  document.getElementById('li-progress').hidden=!importing;document.getElementById('li-reconnect').hidden=true;
  if(importing){var progress=session.progress||{};var bar=document.getElementById('li-progress-bar');bar.max=progress.total||1;bar.value=progress.done||0;document.getElementById('li-progress-text').textContent=(progress.done||0)+' / '+(progress.total||0)+' 篇 · 可关闭窗口，导入期间请保持服务运行';if(!localImportOwnsKbBusy){localImportOwnsKbBusy=true;kbWorking=true;updateKbSelection()}}
  if(rebuild!==false){
    var list=document.getElementById('li-items');list.replaceChildren();
    session.items.forEach(function(item,index){
      var card=liElement('article','li-file');card.dataset.id=item.id;var heading=liElement('div','li-file-heading');var check=liElement('input','li-file-check');check.type='checkbox';check.dataset.id=item.id;check.checked=item.status!=='error'&&!item.duplicate;check.disabled=!editable||item.status==='error'||!!(item.duplicate&&item.duplicate.kind==='existing');check.setAttribute('aria-label','导入 '+item.name);check.onchange=updateLocalImportSelection;
      heading.append(check,liElement('strong','li-filename',item.name),liElement('span','li-format',item.format||'文件'));card.append(heading);
      if(item.status==='error'){card.append(liElement('p','li-error',item.error));list.append(card);return}
      card.append(liElement('p','li-file-meta',item.characters.toLocaleString()+' 字'+(item.pages?' · '+item.pages+' 页':'')+' · '+(item.size/1024).toFixed(1)+' KB'));
      var fields=liElement('div','li-file-fields');var titleLabel=liElement('label','','标题'),title=liElement('input','li-file-title');title.value=item.title;title.maxLength=300;title.disabled=!editable;titleLabel.append(title);var categoryLabel=liElement('label','','分类'),category=liElement('input','li-file-category');category.value='本地资料';category.maxLength=60;category.setAttribute('list','kb-category-options');category.disabled=!editable;categoryLabel.append(category);fields.append(titleLabel,categoryLabel);card.append(fields);
      if(item.duplicate){var duplicate=liElement('p','li-duplicate',item.duplicate.kind==='existing'?'相同正文已入库，将自动跳过。':'与本批其他资料正文相同，默认不勾选。');if(item.duplicate.document){var open=liElement('button','secondary','查看已入库资料');open.type='button';open.onclick=function(){localImportDialog().close();openKbDocument(item.duplicate.document.id,false)};duplicate.append(open)}card.append(duplicate)}
      (item.warnings||[]).forEach(function(warning){card.append(liElement('p','li-help',warning))});
      var details=liElement('details','li-preview'),summary=liElement('summary','','正文预览'+(item.preview_truncated?'（前 8000 字，入库保留完整提取正文）':''));details.open=index===0;details.append(summary,liElement('pre','',item.preview));card.append(details);list.append(card);
    });
  }
  document.querySelectorAll('.li-file-check,.li-file-title,.li-file-category').forEach(function(input){if(!editable)input.disabled=true});
  var results=document.getElementById('li-results');if(session.state==='completed'){
    results.replaceChildren();results.append(liElement('h3','','导入完成'));
    (session.result.documents||[]).forEach(function(doc){var row=liElement('div','li-result-row');row.append(liElement('span','',doc.title+' · '+doc.category));var view=liElement('button','secondary','查看笔记');view.type='button';view.onclick=function(){localImportDialog().close();openKbDocument(doc.id,false)};row.append(view,localOriginalLink(doc));results.append(row)});
    (session.result.skipped||[]).forEach(function(item){results.append(liElement('p','li-help',item.filename+'：'+item.reason))});
    document.getElementById('li-items').hidden=true;
  }else{results.replaceChildren();document.getElementById('li-items').hidden=false}
  updateLocalImportSelection();
}
function liReadFile(file){return new Promise(function(resolve,reject){var reader=new FileReader();reader.onload=function(){resolve({name:file.name,data:String(reader.result).split(',')[1]||''})};reader.onerror=function(){reject(new Error('无法读取 '+file.name))};reader.readAsDataURL(file)})}
async function previewLocalFiles(fileList){
  if(localImportBusy||(localImportSession&&localImportSession.state==='importing'))return;var files=Array.from(fileList||[]);if(!files.length)return;
  localImportDialog();if(files.length>10){liMessage('每次最多选择 10 个文件。',true);return}if(files.some(function(f){return f.size>5*1024*1024})||files.reduce(function(n,f){return n+f.size},0)>20*1024*1024){liMessage('单个文件最多 5 MB，本次合计最多 20 MB。',true);return}
  localImportBusy=true;var sequence=++localImportSequence;document.getElementById('li-files').disabled=true;updateLocalImportSelection();liMessage('正在读取和解析资料，仅生成预览…',false);
  try{
    if(localImportSession){await liPost('discard',{id:localImportSession.id}).catch(function(){});localImportSession=null;liRemember(null)}
    document.getElementById('li-items').replaceChildren();document.getElementById('li-results').replaceChildren();document.getElementById('li-options').hidden=true;document.getElementById('li-category').value='本地资料';document.getElementById('li-tags').value='';
    var payload=await Promise.all(files.map(liReadFile));var session=await liPost('preview',{files:payload},120000);if(sequence!==localImportSequence)return;renderLocalImport(session,true);
  }catch(e){if(sequence===localImportSequence)liMessage('预览失败：'+e.message,true)}
  finally{if(sequence===localImportSequence){localImportBusy=false;document.getElementById('li-files').disabled=false;document.getElementById('li-files').value='';updateLocalImportSelection()}}
}
async function confirmLocalImport(){
  if(localImportBusy||!localImportSession)return;var selections=liSelection();if(!selections.length)return;
  localImportBusy=true;updateLocalImportSelection();liMessage('正在提交确认…',false);
  try{var session=await liPost('confirm',{id:localImportSession.id,selections:selections});renderLocalImport(session,false);if(session.state==='importing')scheduleLocalImportPoll(300)}
  catch(e){liMessage('无法开始导入：'+e.message,true)}
  finally{localImportBusy=false;updateLocalImportSelection()}
}
function scheduleLocalImportPoll(ms){clearTimeout(localImportTimer);localImportTimer=setTimeout(pollLocalImport,ms||1000)}
async function pollLocalImport(){
  if(!localImportSession)return;
  try{
    var session=await api('local-import',{id:localImportSession.id}),previous=localImportSession.state;renderLocalImport(session,false);
    if(session.state==='importing')scheduleLocalImportPoll();
    else{
      if(localImportOwnsKbBusy){kbWorking=false;localImportOwnsKbBusy=false;updateKbSelection()}
      if(session.state==='completed'&&previous!=='completed'){refreshKbDependents();await loadKnowledgeBase(1);kbMessage(session.message,false)}
      if(session.state==='failed'){document.querySelectorAll('.li-file-check,.li-file-title,.li-file-category').forEach(function(input){var item=session.items.find(function(item){return item.id===input.closest('.li-file').dataset.id});input.disabled=item.status==='error'||!!(item.duplicate&&item.duplicate.kind==='existing')});updateLocalImportSelection();kbMessage('本地资料导入失败：'+session.failure_message,true)}
    }
  }catch(e){liMessage('暂时无法检查导入进度：'+e.message,true);document.getElementById('li-reconnect').hidden=false;if(/过期|重启/.test(e.message)){if(localImportOwnsKbBusy){kbWorking=false;localImportOwnsKbBusy=false;updateKbSelection()}liRemember(null);localImportSession=null;document.getElementById('li-upload').hidden=false;document.getElementById('li-files').disabled=false;document.getElementById('li-progress').hidden=true;document.getElementById('li-reconnect').hidden=true;updateLocalImportSelection()}}
}
async function discardLocalImport(){if(localImportBusy||!localImportSession||localImportSession.state==='importing')return;localImportBusy=true;updateLocalImportSelection();try{await liPost('discard',{id:localImportSession.id});localImportSession=null;liRemember(null);clearTimeout(localImportTimer);document.getElementById('li-items').replaceChildren();document.getElementById('li-results').replaceChildren();document.getElementById('li-options').hidden=true;liMessage('已取消预览。选择新文件可继续导入。',false)}catch(e){liMessage(e.message,true)}finally{localImportBusy=false;updateLocalImportSelection()}}
// A reload can resume an import in this tab without storing file contents in the browser.
var localImportRemembered=sessionStorage.getItem('local-import-id');if(localImportRemembered){localImportDialog();api('local-import',{id:localImportRemembered}).then(function(session){renderLocalImport(session,true);if(session.state==='importing')scheduleLocalImportPoll(300)}).catch(function(){liRemember(null)})}
