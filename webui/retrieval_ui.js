/* Bound waits and make stopped/stale requests unable to overwrite a newer view. */
var qaAskController=null,qaAskElapsedTimer=null,runtimeStatusTimer=null;
async function updateRetrievalRuntime(){
  clearTimeout(runtimeStatusTimer);
  try{var data=await requestJson('/api/runtime/status',{},5000),state=data.embedding.state;
    var message=state==='loading'?'本地语义模型正在初始化，此时先使用关键词检索，资料准备好后可再次提问。':state==='failed'?'本地语义模型初始化失败，已保留关键词检索；可重新启动服务后再试。':state==='ready'?'本地检索模型已就绪。':'首次语义检索会准备本地模型；关键词检索可直接使用。';
    ['qa-runtime','research-runtime'].forEach(function(id){var el=document.getElementById(id);if(el){el.textContent=message;el.dataset.state=state}});
    if(state==='loading')runtimeStatusTimer=setTimeout(updateRetrievalRuntime,2000);
  }catch(error){['qa-runtime','research-runtime'].forEach(function(id){var el=document.getElementById(id);if(el)el.textContent='无法读取服务状态：'+error.message+'，请刷新网页或检查服务。'})}
}
async function doAsk(){
  var question=document.getElementById('qa-question').value.trim();if(!question){document.getElementById('qa-result').replaceChildren(qaElement('p','qa-source-warning','请先填写问题。'));return}
  if(qaAskController)return;
  var sequence=++qaAskSequence,controller=new AbortController(),target=document.getElementById('qa-result'),submit=document.getElementById('qa-submit'),stop=document.getElementById('qa-stop'),started=Date.now();qaAskController=controller;
  submit.disabled=true;submit.textContent='生成中…';stop.hidden=false;
  var status=qaElement('p','loading','正在检索资料并生成回答…');status.setAttribute('role','status');target.replaceChildren(status);
  qaAskElapsedTimer=setInterval(function(){if(sequence!==qaAskSequence)return;var seconds=Math.floor((Date.now()-started)/1000);status.textContent='正在检索资料并生成回答…已等待 '+seconds+' 秒。'+(seconds>=15?'模型回复可能需要一些时间，可停止等待。':'')},1000);
  try{var query=new URLSearchParams({question:question,top_k:5,method:document.getElementById('qa-method').value});var data=await requestJson('/api/ask?'+query,{signal:controller.signal},55000);if(sequence===qaAskSequence)renderQaAnswer(data,target)}
  catch(error){if(sequence===qaAskSequence)target.replaceChildren(qaElement('p',error.name==='AbortError'?'qa-source-hint':'error',error.name==='AbortError'?'已停止等待。服务端请求可能仍在完成，稍后可再次提问；其他检索仍可使用。':'问答失败：'+error.message))}
  finally{if(sequence===qaAskSequence){clearInterval(qaAskElapsedTimer);qaAskController=null;submit.disabled=false;submit.textContent='提问';stop.hidden=true}}
}
function stopQaWaiting(){if(qaAskController)qaAskController.abort()}
document.addEventListener('DOMContentLoaded',updateRetrievalRuntime);
