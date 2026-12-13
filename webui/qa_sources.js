/* Numbered answer evidence. Quotes remain visible even if a note later changes. */
var qaSourceSequence=0,qaAskSequence=0;
function qaElement(tag,className,text){var el=document.createElement(tag);if(className)el.className=className;if(text!==undefined)el.textContent=text;return el}
function qaWebLink(url,label){try{var parsed=new URL(url);if(!['https:','http:'].includes(parsed.protocol))return null;var a=qaElement('a','qa-original',label);a.href=parsed.href;a.target='_blank';a.rel='noopener noreferrer';return a}catch(e){return null}}
function qaCitationButton(source){var button=qaElement('button','qa-citation','['+source.citation_id+']');button.type='button';button.title=source.title+' · '+source.section;button.setAttribute('aria-label','查看来源 '+source.citation_id+'：'+source.title);button.onclick=function(){openQaSource(source)};return button}
function linkQaCitations(box,sources){
  var byId=new Map(sources.map(function(s){return [Number(s.citation_id),s]}));var cited=new Set();
  var walker=document.createTreeWalker(box,NodeFilter.SHOW_TEXT),nodes=[],node;
  while(node=walker.nextNode()){if(!node.parentElement.closest('pre,code,a,button'))nodes.push(node)}
  nodes.forEach(function(textNode){
    var text=textNode.textContent,pattern=/\[(\d{1,3}(?:\s*[,，、]\s*\d{1,3})*)\]/g,match,offset=0,fragment=document.createDocumentFragment(),replaced=false;
    while(match=pattern.exec(text)){
      fragment.appendChild(document.createTextNode(text.slice(offset,match.index)));
      var ids=match[1].match(/\d+/g).map(Number);
      if(ids.every(function(id){return byId.has(id)})){ids.forEach(function(id){cited.add(id);fragment.appendChild(qaCitationButton(byId.get(id)))});replaced=true}
      else fragment.appendChild(document.createTextNode(match[0]));
      offset=pattern.lastIndex;
    }
    if(replaced){fragment.appendChild(document.createTextNode(text.slice(offset)));textNode.replaceWith(fragment)}
  });return cited;
}
function qaSourceCard(source){
  var card=qaElement('div','qa-source-card');var button=qaElement('button','qa-source-open');button.type='button';
  button.append(qaElement('span','qa-source-number',String(source.citation_id)),qaElement('span','qa-source-title',source.title));button.onclick=function(){openQaSource(source)};
  var meta=qaElement('div','qa-source-meta',[source.category,source.section,'正文第 '+source.start_line+'–'+source.end_line+' 行'].filter(Boolean).join(' · '));
  card.append(button,meta,qaElement('p','qa-source-preview',source.excerpt));return card;
}
function renderQaTrace(trace,target){
  if(!trace||!trace.steps||!trace.steps.length)return;
  var details=qaElement('details','qa-trace');details.append(qaElement('summary','','查看追踪详情 · '+trace.total_ms+' ms'));
  trace.steps.forEach(function(step){details.append(qaElement('div','qa-trace-step',step.step+' · '+step.duration_ms+' ms'+(step.detail?' · '+step.detail:'')))});target.append(details);
}
function renderQaAnswer(data,target){
  target.replaceChildren();var answer=qaElement('div','answer-box');renderKbMarkdown(data.answer||'',answer);target.append(answer);
  if(data.notice)target.prepend(qaElement('p','qa-source-warning',data.notice));
  var sources=(data.sources||[]).filter(function(s){return Number.isInteger(s.citation_id)&&s.document_id&&typeof s.excerpt==='string'});
  var cited=linkQaCitations(answer,sources);
  if(sources.length){
    var panel=qaElement('section','qa-evidence');panel.append(qaElement('h3','','回答来源'));
    panel.append(qaElement('p','qa-source-hint',cited.size?'点击答案中的编号或下方片段，查看笔记并定位原文。':'模型未标注引用编号，下方为检索参考片段。'));
    sources.filter(function(s){return cited.has(s.citation_id)}).forEach(function(s){panel.append(qaSourceCard(s))});
    var other=sources.filter(function(s){return !cited.has(s.citation_id)});
    if(other.length){var details=qaElement('details','qa-other-sources');details.open=!cited.size;details.append(qaElement('summary','','其他检索片段（'+other.length+'）'));other.forEach(function(s){details.append(qaSourceCard(s))});panel.append(details)}
    if(data.citations&&data.citations.unknown_ids&&data.citations.unknown_ids.length)panel.append(qaElement('p','qa-source-warning','答案中有无法核对的引用编号：'+data.citations.unknown_ids.map(function(id){return '['+id+']'}).join('、')+'。请以实际原文为准。'));
    target.append(panel);
  }
  if(typeof renderGraphEvidence==='function')renderGraphEvidence(data.graph,sources,target);
  renderQaTrace(data.trace,target);
  if(typeof attachEvidenceCheck==='function')attachEvidenceCheck(data,target);
}
function qaSourceDialog(){
  var dialog=document.getElementById('qa-source-dialog');if(dialog)return dialog;
  dialog=qaElement('dialog','qa-source-dialog');dialog.id='qa-source-dialog';dialog.setAttribute('aria-labelledby','qa-source-heading');
  var head=qaElement('div','qa-source-header'),title=qaElement('h2');title.id='qa-source-heading';
  var close=qaElement('button','qa-close','关闭');close.type='button';close.onclick=function(){dialog.close()};head.append(title,close);
  var scroll=qaElement('div','qa-source-scroll');scroll.id='qa-source-scroll';dialog.append(head,scroll);dialog.addEventListener('close',function(){qaSourceSequence++});document.body.append(dialog);return dialog;
}
function renderQaLocatedBody(body,location,target){
  target.replaceChildren();var highlighted=null;
  if(typeof marked==='undefined'){
    body.split('\n').forEach(function(line,index){var block=qaElement('div','qa-source-block',line||' ');block.style.whiteSpace='pre-wrap';if(location&&index+1>=location.start_line&&index+1<=location.end_line){block.classList.add('qa-source-highlight');highlighted=highlighted||block}target.append(block)});return highlighted;
  }
  var tokens=marked.lexer(body),offset=0;
  // Preserve reference-style Markdown links while rendering each locatable block.
  var definitions=Object.keys(tokens.links||{}).map(function(label){var link=tokens.links[label];return '['+label+']: <'+link.href.replace(/[<>]/g,encodeURIComponent)+'>'+(link.title?' "'+link.title.replace(/"/g,'&quot;')+'"':'')}).join('\n');
  tokens.forEach(function(token){
    var raw=token.raw||'',position=raw?body.indexOf(raw,offset):-1,start=position>=0?body.slice(0,position).split('\n').length:0,end=start+raw.replace(/\n+$/,'').split('\n').length-1;if(position>=0)offset=position+raw.length;
    if(token.type==='space'||token.type==='def')return;
    var block=qaElement('div','qa-source-block');renderKbMarkdown(raw+(definitions?'\n\n'+definitions:''),block);
    if(location&&position>=0&&start<=location.end_line&&end>=location.start_line){block.classList.add('qa-source-highlight');block.setAttribute('aria-label','回答引用的原文');highlighted=highlighted||block}
    target.append(block);
  });return highlighted;
}
async function openQaSource(source){
  var dialog=qaSourceDialog(),sequence=++qaSourceSequence,scroll=document.getElementById('qa-source-scroll');scroll.replaceChildren();
  document.getElementById('qa-source-heading').textContent='['+source.citation_id+'] '+source.title;
  scroll.append(qaElement('div','qa-source-meta',[source.category,source.section,'回答时正文第 '+source.start_line+'–'+source.end_line+' 行'].filter(Boolean).join(' · ')));
  var original=source.source_type==='local'?localOriginalLink(source):qaWebLink(source.url,'打开小红书原文 ↗');if(original)scroll.append(original);
  var snapshot=qaElement('section','qa-source-snapshot');snapshot.append(qaElement('h3','','回答时的原文片段'));
  var quote=qaElement('div','qa-source-quote');quote.textContent=source.excerpt;snapshot.append(quote);scroll.append(snapshot);
  var status=qaElement('p','qa-source-status','正在打开本地笔记…');status.setAttribute('role','status');scroll.append(status);
  if(!dialog.open)dialog.showModal();scroll.scrollTop=0;
  try{
    var data=await requestJson('/api/qa/source',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:source})});if(sequence!==qaSourceSequence||!dialog.open)return;
    if(original&&data.document.source_type==='local')original.href='/api/local-import/original?id='+encodeURIComponent(data.document.id);
    status.textContent=data.message;if(!data.located)status.classList.add('qa-source-warning');
    var current=qaElement('section','qa-source-current');current.append(qaElement('h3','','当前笔记 · '+data.document.title));
    if(data.location)current.append(qaElement('p','qa-source-meta','已定位正文第 '+data.location.start_line+'–'+data.location.end_line+' 行'));
    var body=qaElement('div','qa-source-body');current.append(body);scroll.append(current);
    var highlighted=renderQaLocatedBody(data.document.body,data.located?data.location:null,body);
    if(typeof attachImageSourceLinks==='function')attachImageSourceLinks(current,data.document,source);
    if(highlighted){var jump=qaElement('button','qa-jump','跳到高亮原文 ↓');jump.type='button';jump.onclick=function(){highlighted.scrollIntoView({block:'center',behavior:'smooth'})};status.after(jump);requestAnimationFrame(function(){if(sequence===qaSourceSequence&&dialog.open)highlighted.scrollIntoView({block:'center',behavior:'instant'})})}
  }catch(e){if(sequence===qaSourceSequence){status.textContent='无法打开当前笔记：'+e.message;status.classList.add('qa-source-warning')}}
}
