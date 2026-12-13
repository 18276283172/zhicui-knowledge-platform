/* Original-image evidence: local galleries, OCR quadrilaterals and source-note navigation. */
var imageSourceSequence=0,imageSourceTimer=null,imageSourceContext=null,imageSourceJob=null,imageSourceZoom=1,imageSourceSelected=null,imageSearchSequence=0;
function imageEl(tag,cls,text){var el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el}
function imageButton(text,action){var button=imageEl('button','image-source-button',text);button.type='button';button.onclick=action;return button}
function imageSourceDialog(){
  var dialog=document.getElementById('image-source-dialog');if(dialog)return dialog;
  dialog=imageEl('dialog','image-source-dialog');dialog.id='image-source-dialog';dialog.setAttribute('aria-labelledby','image-source-title');
  var header=imageEl('div','image-source-header'),title=imageEl('h2','','图片原文定位');title.id='image-source-title';header.append(title,imageButton('关闭',function(){dialog.close()}));
  var body=imageEl('div','image-source-body');body.id='image-source-body';dialog.append(header,body);
  dialog.addEventListener('close',function(){imageSourceSequence++;clearTimeout(imageSourceTimer);imageSourceJob=null});document.body.append(dialog);return dialog;
}
function sourceImageButton(doc,source){
  return imageButton('图片原文定位',function(){openImageSource({document_id:doc.id,source:source||undefined,quote:source?.excerpt||''})});
}
function attachImageSourceLinks(container,doc,source){
  var images=[...container.querySelectorAll('img')].filter(function(img){return new URL(img.src,location.href).origin===location.origin&&new URL(img.src,location.href).pathname.startsWith('/images/')});
  if(!images.length)return;
  var actions=imageEl('div','image-source-entry');actions.append(sourceImageButton(doc,source),imageEl('span','','查看原图、OCR 原文与文字位置'));container.prepend(actions);
  images.forEach(function(img){img.classList.add('image-source-clickable');img.tabIndex=0;img.setAttribute('role','button');img.setAttribute('aria-label','定位图片原文：'+(img.alt||'笔记图片'));
    function open(){var name=decodeURIComponent(new URL(img.src).pathname.slice('/images/'.length));openImageSource({document_id:doc.id,source:source||undefined,image_name:name,quote:source?.excerpt||''})}
    img.addEventListener('click',open);img.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();open()}});
  });
}
async function openImageSource(options){
  var dialog=imageSourceDialog(),sequence=++imageSourceSequence,body=document.getElementById('image-source-body');clearTimeout(imageSourceTimer);imageSourceContext=null;imageSourceJob=null;
  body.replaceChildren(imageEl('p','image-source-status','正在查找对应笔记与原图…'));if(!dialog.open)dialog.showModal();
  try{
    var data=await requestJson('/api/image-sources',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({document_id:options.document_id,source:options.source,image_name:options.image_name})});
    if(sequence!==imageSourceSequence||!dialog.open)return;
    imageSourceContext={data:data,options:options,index:0};body.replaceChildren();document.getElementById('image-source-title').textContent='图片原文定位 · '+data.document.title;
    var top=imageEl('div','image-source-top'),meta=imageEl('p','image-source-meta',data.document.category+' · '+data.message);top.append(meta);
    var actions=imageEl('div','image-source-actions');actions.append(imageButton('查看来源笔记',function(){dialog.close();openKbDocument(data.document.id,false)}));
    var original=qaWebLink(data.document.url,'打开平台原文 ↗');if(original)actions.append(original);top.append(actions);
    if(data.documents.length>1){var choose=imageEl('select');choose.setAttribute('aria-label','选择图片对应笔记');data.documents.forEach(function(doc){var option=imageEl('option','',doc.title);option.value=doc.id;option.selected=doc.id===data.document.id;choose.append(option)});choose.onchange=function(){openImageSource({...options,document_id:choose.value,source:undefined})};top.append(imageEl('p','image-source-meta','此图被多篇笔记引用，请选择要核对的来源。'),choose)}
    body.append(top);
    if(options.quote){var details=imageEl('details','image-source-excerpt'),summary=imageEl('summary','','核对回答时的引用片段');details.append(summary,imageEl('p','',options.quote));body.append(details)}
    if(!data.images.length){body.append(imageEl('p','image-source-empty','这篇笔记没有可定位的本地图片。外链或未下载的图片不会自动获取。'));return}
    var thumbnails=imageEl('div','image-source-thumbnails');thumbnails.setAttribute('aria-label','选择笔记图片');data.images.forEach(function(image,index){var button=imageButton('第 '+(index+1)+' 张'+(image.available?'':'（缺失）'),function(){selectSourceImage(index)});button.dataset.index=index;button.setAttribute('aria-pressed','false');if(image.available){var img=imageEl('img');img.src=image.src;img.alt='';img.loading='lazy';button.prepend(img)}thumbnails.append(button)});body.append(thumbnails);
    var tools=imageEl('div','image-source-controls'),input=imageEl('input');input.id='image-source-query';input.maxLength=200;input.placeholder='输入图中的原句或关键词';input.setAttribute('aria-label','图片原文定位关键词');input.value=options.query||'';input.onkeydown=function(e){if(e.key==='Enter')startImageLocate()};
    var locate=imageButton('识别并定位',startImageLocate);locate.id='image-source-locate';var all=imageEl('label','image-source-toggle'),checkbox=imageEl('input');checkbox.type='checkbox';checkbox.id='image-source-all-boxes';checkbox.onchange=drawImageBoxes;all.append(checkbox,document.createTextNode('显示全部文字框'));tools.append(input,locate,all);body.append(tools);
    var status=imageEl('p','image-source-status');status.id='image-source-status';status.setAttribute('role','status');status.setAttribute('aria-live','polite');body.append(status);
    var layout=imageEl('div','image-source-layout'),picture=imageEl('section','image-source-picture'),zoom=imageEl('div','image-source-zoom');
    var value=imageEl('span','','100%');value.id='image-source-zoom-value';zoom.append(imageButton('−',function(){setImageSourceZoom(imageSourceZoom/1.3)}),value,imageButton('+',function(){setImageSourceZoom(imageSourceZoom*1.3)}),imageButton('适配图片',function(){setImageSourceZoom(1)}));
    var viewport=imageEl('div','image-source-viewport');viewport.id='image-source-viewport';var canvas=imageEl('div','image-source-canvas');canvas.id='image-source-canvas';var img=imageEl('img');img.id='image-source-original';img.alt='笔记原始图片';img.onerror=function(){if(img.isConnected&&dialog.open)document.getElementById('image-source-status').textContent='原图加载失败，文件可能已删除。请重新打开来源。'};var svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.id='image-source-overlay';svg.setAttribute('aria-label','图片文字定位框');canvas.append(img,svg);viewport.append(canvas);picture.append(zoom,viewport);
    var text=imageEl('section','image-source-text');text.append(imageEl('h3','','OCR 原文'));var list=imageEl('div');list.id='image-source-lines';text.append(list);layout.append(picture,text);body.append(layout);
    var preferred=data.images.findIndex(function(image){return image.name===options.image_name});selectSourceImage(preferred>=0?preferred:0);
  }catch(error){if(sequence===imageSourceSequence&&dialog.open)body.replaceChildren(imageEl('p','image-source-error','无法打开图片来源：'+error.message))}
}
function selectSourceImage(index){
  if(!imageSourceContext)return;clearTimeout(imageSourceTimer);imageSourceSequence++;imageSourceContext.index=index;imageSourceJob=null;imageSourceSelected=null;
  var image=imageSourceContext.data.images[index];document.querySelectorAll('.image-source-thumbnails button').forEach(function(button){button.setAttribute('aria-pressed',String(Number(button.dataset.index)===index))});
  document.getElementById('image-source-original').src=image.available?image.src:'';document.getElementById('image-source-original').hidden=!image.available;document.getElementById('image-source-overlay').replaceChildren();document.getElementById('image-source-lines').replaceChildren(imageEl('p','image-source-meta',image.available?'识别后可点击文字，在原图中查看对应位置。':'本地原图已缺失，无法定位。'));
  document.getElementById('image-source-locate').disabled=!image.available;document.getElementById('image-source-status').textContent=image.available?(image.cached?'正在读取已保存的图片文字位置…':'这张图片尚未保存文字坐标，点击“识别并定位”运行本地 OCR。'):'原图已缺失；可返回来源笔记核对其他内容。';setImageSourceZoom(1);
  if(image.cached)startImageLocate();
}
function setImageSourceZoom(value){imageSourceZoom=Math.min(4,Math.max(1,value));var canvas=document.getElementById('image-source-canvas');if(!canvas)return;canvas.style.width=(imageSourceZoom*100)+'%';document.getElementById('image-source-zoom-value').textContent=Math.round(imageSourceZoom*100)+'%'}
async function startImageLocate(){
  if(!imageSourceContext)return;var sequence=++imageSourceSequence;clearTimeout(imageSourceTimer);imageSourceJob=null;document.getElementById('image-source-overlay').replaceChildren();document.getElementById('image-source-lines').replaceChildren(imageEl('p','image-source-meta','正在读取图片原文…'));var button=document.getElementById('image-source-locate'),status=document.getElementById('image-source-status');button.disabled=true;status.textContent='正在本地识别图片文字，首次识别需要加载 OCR 模型…';
  var data=imageSourceContext.data,image=data.images[imageSourceContext.index],query=document.getElementById('image-source-query').value.trim();
  try{var job=await requestJson('/api/image-sources/locate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({document_id:data.document.id,image_name:image.name,excerpt:query?'':imageSourceContext.options.quote||'',query:query})});if(sequence!==imageSourceSequence)return;await pollImageLocate(job,sequence)}
  catch(error){if(sequence===imageSourceSequence){status.textContent='图片定位失败：'+error.message;button.disabled=false}}
}
async function pollImageLocate(job,sequence){
  if(sequence!==imageSourceSequence||!document.getElementById('image-source-dialog').open)return;
  var status=document.getElementById('image-source-status');status.textContent=job.message;
  if(job.status==='completed'){imageSourceJob=job;imageSourceContext.data.images[imageSourceContext.index].cached=!!job.cache_saved;renderImageLines();drawImageBoxes();document.getElementById('image-source-locate').disabled=false;return}
  if(job.status==='failed'){document.getElementById('image-source-locate').disabled=false;return}
  imageSourceTimer=setTimeout(async function(){try{var data=await requestJson('/api/image-sources/job?id='+encodeURIComponent(job.id));await pollImageLocate(data,sequence)}catch(error){if(sequence===imageSourceSequence){status.textContent='无法读取定位进度：'+error.message+'。可点击“识别并定位”重试。';document.getElementById('image-source-locate').disabled=false}}},800);
}
function renderImageLines(){
  var list=document.getElementById('image-source-lines');list.replaceChildren();var evidence=imageSourceJob.evidence;
  if(!evidence.blocks.length){list.append(imageEl('p','image-source-meta','未识别到文字。图片仍可放大查看。'));return}
  list.append(imageEl('p','image-source-meta',evidence.engine+' · '+evidence.blocks.length+' 个文字框 · '+evidence.matched_count+' 个匹配；OCR 可能存在识别误差。'));
  evidence.blocks.forEach(function(block){var button=imageButton('',function(){imageSourceSelected=block.id;drawImageBoxes();jumpImageBox(block);list.querySelectorAll('[data-block-id]').forEach(function(el){el.classList.toggle('selected',Number(el.dataset.blockId)===block.id)})});button.className='image-source-line'+(block.matched?' matched':'');button.dataset.blockId=block.id;button.append(imageEl('span','image-source-line-number',String(block.id+1)),imageEl('span','image-source-line-text',block.text));button.title='识别置信度 '+Math.round(block.confidence*100)+'%；点击定位原图';list.append(button)});
}
function drawImageBoxes(){
  var svg=document.getElementById('image-source-overlay');if(!svg||!imageSourceJob)return;var evidence=imageSourceJob.evidence,all=document.getElementById('image-source-all-boxes').checked;svg.replaceChildren();svg.setAttribute('viewBox',`0 0 ${evidence.width} ${evidence.height}`);
  evidence.blocks.forEach(function(block){if(!all&&!block.matched&&block.id!==imageSourceSelected)return;var polygon=document.createElementNS('http://www.w3.org/2000/svg','polygon');polygon.setAttribute('points',block.quad.map(function(point){return point.join(',')}).join(' '));polygon.setAttribute('class',block.id===imageSourceSelected?'selected':block.matched?'matched':'');polygon.setAttribute('vector-effect','non-scaling-stroke');var title=document.createElementNS('http://www.w3.org/2000/svg','title');title.textContent=block.text;polygon.append(title);svg.append(polygon)});
}
function jumpImageBox(block){var evidence=imageSourceJob.evidence,viewport=document.getElementById('image-source-viewport'),canvas=document.getElementById('image-source-canvas'),scale=canvas.clientWidth/evidence.width;var x=block.quad.reduce((sum,p)=>sum+p[0],0)/4,y=block.quad.reduce((sum,p)=>sum+p[1],0)/4;viewport.scrollTo({left:x*scale-viewport.clientWidth/2,top:y*scale-viewport.clientHeight/2,behavior:'smooth'})}

// Replace the old HTML-string cards with safe DOM cards and a real image-source action.
async function doImgSearch(){
  var query=document.getElementById('img-query').value.trim();if(!query)return;var sequence=++imageSearchSequence,target=document.getElementById('img-result');target.replaceChildren(imageEl('div','loading','搜索图片…'));
  try{var data=await api('search-images',{query:query,top_k:10});if(sequence!==imageSearchSequence)return;target.replaceChildren();if(!data.results.length){target.append(imageEl('p','image-source-empty','未找到匹配图片'));return}
    var grid=imageEl('div','img-grid');data.results.forEach(function(result){var name=String(result.image_path||'').replace(/\\/g,'/').split('/').pop();var src='/images/'+encodeURIComponent(name),card=imageEl('article','img-card'),preview=imageButton('查看大图',function(){openLightbox(src)});preview.className='image-search-preview';var img=imageEl('img');img.src=src;img.alt=result.post_title||'笔记图片';img.loading='lazy';preview.prepend(img);card.append(preview);
      var info=imageEl('div','info');info.append(imageEl('h4','',result.post_title||'未命名笔记'),imageEl('p','',result.category||''),imageEl('p','image-source-meta',(result.content||'').slice(0,100)),imageButton('图片原文定位',function(){openImageSource({image_name:name,query:query})}));card.append(info);grid.append(card)});target.append(grid);
  }catch(error){if(sequence===imageSearchSequence)target.replaceChildren(imageEl('div','error','搜图失败：'+error.message))}
}
