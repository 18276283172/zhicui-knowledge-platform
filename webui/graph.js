'use strict';
// Keep the local SVG and camera alive when switching tabs. No animation or external assets.
let chart=null, graphVersion=null, currentNodes=[], refreshing=false, refreshAgain=false;
let renderCount=0, currentCategories=[];
const state=document.getElementById('state'), msg=document.getElementById('msg'), main=document.getElementById('main');
const isConcept=node=>/^(kw:|ent:)/.test(node.id);
function announceReady(){if(parent!==window)parent.postMessage({type:'graph:ready'},location.origin)}
function showState(title,detail,error=false){state.replaceChildren();const symbol=document.createElement('strong');symbol.textContent='◇';const text=document.createElement('span');text.textContent=title;const help=document.createElement('p');help.textContent=detail;state.append(symbol,text,help);state.classList.toggle('error',error);state.hidden=false}
function seed(text){let value=2166136261;for(const ch of String(text))value=Math.imul(value^ch.charCodeAt(0),16777619);return (value>>>0)/4294967296}

class BoxIndex{
  constructor(size=80){this.size=size;this.cells=new Map()}
  keys(box){const keys=[];for(let x=Math.floor(box.x/this.size);x<=Math.floor((box.x+box.w)/this.size);x++)for(let y=Math.floor(box.y/this.size);y<=Math.floor((box.y+box.h)/this.size);y++)keys.push(x+','+y);return keys}
  add(box){for(const key of this.keys(box)){if(!this.cells.has(key))this.cells.set(key,[]);this.cells.get(key).push(box)}}
  hits(box){for(const key of this.keys(box))for(const other of this.cells.get(key)||[])if(box.x<other.x+other.w&&box.x+box.w>other.x&&box.y<other.y+other.h&&box.y+box.h>other.y)return true;return false}
}

function placeNodes(nodes,edges,aspect=1.7){
  const byId=new Map(nodes.map(n=>[n.id,n])),posts=nodes.filter(n=>!isConcept(n)),concepts=nodes.filter(isConcept);
  const owners=new Map(concepts.map(n=>[n.id,[]])),satellites=new Map(posts.map(n=>[n.id,[]]));
  for(const edge of edges){const a=byId.get(edge.source),b=byId.get(edge.target);if(isConcept(a)&&!isConcept(b))owners.get(a.id).push(b);if(isConcept(b)&&!isConcept(a))owners.get(b.id).push(a)}
  for(const node of concepts){const near=[...new Set(owners.get(node.id))];owners.set(node.id,near);if(near.length===1)satellites.get(near[0].id).push(node)}
  posts.sort((a,b)=>a.category-b.category||a.id.localeCompare(b.id));
  const maxLeaves=Math.max(0,...[...satellites.values()].map(list=>list.length));
  const clusterRadius=110+Math.max(0,Math.ceil(maxLeaves/10)-1)*65,step=clusterRadius*2+125;
  const columns=Math.max(1,Math.ceil(Math.sqrt(posts.length*Math.min(2.2,Math.max(.55,aspect)))));
  posts.forEach((node,i)=>{const row=Math.floor(i/columns),col=i%columns;node.x=(row%2?columns-1-col:col)*step;node.y=row*step;
    const leaves=satellites.get(node.id).sort((a,b)=>a.id.localeCompare(b.id));
    leaves.forEach((leaf,j)=>{const ring=Math.floor(j/10),count=Math.min(10,leaves.length-ring*10),angle=(j%10)*Math.PI*2/count-Math.PI/2+ring*.3;const radius=110+ring*65;leaf.x=node.x+Math.cos(angle)*radius;leaf.y=node.y+Math.sin(angle)*radius})});
  const center={x:posts.reduce((v,n)=>v+n.x,0)/Math.max(1,posts.length),y:posts.reduce((v,n)=>v+n.y,0)/Math.max(1,posts.length)};
  let detached=0;
  for(const node of concepts){const near=owners.get(node.id);if(near.length===1)continue;
    if(near.length){const angle=seed(node.id)*Math.PI*2;node.x=near.reduce((v,n)=>v+n.x,0)/near.length+Math.cos(angle)*45;node.y=near.reduce((v,n)=>v+n.y,0)/near.length+Math.sin(angle)*45}
    else{const angle=detached*2.399963,radius=posts.length?clusterRadius+150+Math.sqrt(detached)*80:Math.sqrt(detached)*115;node.x=center.x+Math.cos(angle)*radius;node.y=center.y+Math.sin(angle)*radius;detached++}}
  // Bounded, deterministic spatial repulsion; no continuous force simulation.
  for(let pass=0;pass<18;pass++){
    const cells=new Map(),size=86;let moved=0;
    nodes.forEach((node,index)=>{const key=Math.floor(node.x/size)+','+Math.floor(node.y/size);if(!cells.has(key))cells.set(key,[]);cells.get(key).push(index)});
    nodes.forEach((node,i)=>{const gx=Math.floor(node.x/size),gy=Math.floor(node.y/size);for(let x=gx-1;x<=gx+1;x++)for(let y=gy-1;y<=gy+1;y++)for(const j of cells.get(x+','+y)||[]){if(j<=i)continue;const other=nodes[j];let dx=other.x-node.x,dy=other.y-node.y,d=Math.hypot(dx,dy);const gap=isConcept(node)&&isConcept(other)?72:86;if(d>=gap)continue;if(d<.01){const angle=seed(node.id+'|'+other.id)*Math.PI*2;dx=Math.cos(angle);dy=Math.sin(angle);d=1}const push=(gap-d)*.53,weight=isConcept(node)?(isConcept(other)?.5:1):0;node.x-=dx/d*push*weight;node.y-=dy/d*push*weight;other.x+=dx/d*push*(1-weight);other.y+=dy/d*push*(1-weight);moved++}});
    if(!moved)break;
  }
  return nodes;
}

const SVG_NS='http://www.w3.org/2000/svg';
function svgElement(tag,attributes={}){const el=document.createElementNS(SVG_NS,tag);for(const [name,value] of Object.entries(attributes))el.setAttribute(name,value);return el}
class GraphCanvas{
  constructor(container,nodes,edges,categories){
    this.container=container;this.nodes=nodes;this.edges=edges;this.categories=categories;this.zoom=1;this.fitZoom=1;this.pan={x:0,y:0};this.selected=null;this.hovered=null;this.query='';this.drag=null;this.width=1000;this.height=700;this.measured=false;this.manualView=false;this.frame=0;this.disposed=false;
    this.measure=document.createElement('canvas').getContext('2d');
    this.svg=svgElement('svg',{viewBox:'0 0 1000 700',width:'100%',height:'100%',role:'img','aria-label':'可拖动和缩放的知识图谱',tabindex:'0'});
    this.svg.style.touchAction='none';this.svg.style.cursor='grab';this.svg.style.userSelect='none';
    this.scene=svgElement('g');this.links=svgElement('g',{'aria-hidden':'true'});this.dots=svgElement('g');this.scene.append(this.links,this.dots);this.svg.append(this.scene);
    this.byId=new Map(nodes.map(node=>[node.id,node]));this.nodeElements=new Map();this.edgeElements=[];this.adjacency=new Map(nodes.map(node=>[node.id,new Set()]));this.incident=new Map(nodes.map(node=>[node.id,[]]));
    for(const edge of edges){
      const from=this.byId.get(edge.source),to=this.byId.get(edge.target);if(!from||!to)continue;
      const line=svgElement('line',{x1:from.x,y1:from.y,x2:to.x,y2:to.y,stroke:edge.type==='similar'?'#c9a5ad':edge.type==='entity'?'#9cb6d2':'#c1cfdf','stroke-width':edge.type==='similar'?1.2:.85,opacity:.48,'vector-effect':'non-scaling-stroke'});
      this.links.append(line);const record={line,from,to};this.edgeElements.push(record);this.incident.get(from.id).push(record);this.incident.get(to.id).push(record);this.adjacency.get(from.id).add(to.id);this.adjacency.get(to.id).add(from.id);
    }
    for(const node of nodes){
      const group=svgElement('g',{transform:`translate(${node.x} ${node.y})`,'data-node-id':node.id,'class':'graph-node',tabindex:'0',role:'button','aria-label':node.name+'，'+categories[node.category].name});group.style.cursor='pointer';
      const title=svgElement('title');title.textContent=node.name+' · '+categories[node.category].name;
      const circle=svgElement('circle',{r:10,fill:node.itemStyle?.color||'#7495c8',stroke:'#fff','stroke-width':2,'vector-effect':'non-scaling-stroke'});
      const label=svgElement('text',{'text-anchor':'middle',fill:isConcept(node)?'#65788f':'#304766','pointer-events':'none','paint-order':'stroke',stroke:'#fff','stroke-width':3,'stroke-linejoin':'round','vector-effect':'non-scaling-stroke'});
      group.append(title,circle,label);
      group.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();this.focusNode(node.id)}});
      group.addEventListener('pointerenter',()=>{this.hovered=node.id;this.scheduleLabels()});group.addEventListener('pointerleave',()=>{this.hovered=null;this.scheduleLabels()});
      this.dots.append(group);this.nodeElements.set(node.id,{group,circle,label,lines:[],radius:0});
    }
    container.replaceChildren(this.svg);this.resize();
    this.svg.addEventListener('pointerdown',event=>{if(event.button!==0)return;event.preventDefault();const target=event.target.closest('[data-node-id]'),id=target?.getAttribute('data-node-id'),p=this.point(event),node=this.byId.get(id);this.drag={id,start:p,pan:{...this.pan},offset:node?{x:node.x-(p.x-this.pan.x)/this.zoom,y:node.y-(p.y-this.pan.y)/this.zoom}:null,moved:false};this.svg.setPointerCapture(event.pointerId);this.svg.style.cursor='grabbing'});
    this.svg.addEventListener('pointermove',event=>{if(!this.drag)return;const p=this.point(event),dx=p.x-this.drag.start.x,dy=p.y-this.drag.start.y;if(Math.abs(dx)+Math.abs(dy)>3)this.drag.moved=true;if(!this.drag.moved)return;this.manualView=true;
      if(this.drag.id){const node=this.byId.get(this.drag.id);node.x=(p.x-this.pan.x)/this.zoom+this.drag.offset.x;node.y=(p.y-this.pan.y)/this.zoom+this.drag.offset.y;this.nodeElements.get(node.id).group.setAttribute('transform',`translate(${node.x} ${node.y})`);for(const edge of this.incident.get(node.id)){edge.line.setAttribute('x1',edge.from.x);edge.line.setAttribute('y1',edge.from.y);edge.line.setAttribute('x2',edge.to.x);edge.line.setAttribute('y2',edge.to.y)}this.scheduleLabels()}
      else{this.pan.x=this.drag.pan.x+dx;this.pan.y=this.drag.pan.y+dy;this.transform()}});
    const release=event=>{if(!this.drag)return;if(event.type==='pointerup'&&!this.drag.moved){if(this.drag.id)this.focusNode(this.drag.id);else this.clearSelection()}this.drag=null;this.svg.style.cursor='grab';this.scheduleLabels()};
    this.svg.addEventListener('pointerup',release);this.svg.addEventListener('pointercancel',release);
    this.svg.addEventListener('wheel',event=>{event.preventDefault();this.scaleBy(Math.exp(-event.deltaY*.0015),this.point(event))},{passive:false});
    this.svg.addEventListener('keydown',event=>{if(event.key==='+'||event.key==='='){event.preventDefault();this.scaleBy(1.2)}if(event.key==='-'){event.preventDefault();this.scaleBy(1/1.2)}if(event.key==='0'){event.preventDefault();this.resetView()}if(event.key==='Escape')this.clearSelection()});
  }
  point(event){const p=this.svg.createSVGPoint();p.x=event.clientX;p.y=event.clientY;return p.matrixTransform(this.svg.getScreenCTM().inverse())}
  fit(){
    const xs=this.nodes.map(n=>n.x),ys=this.nodes.map(n=>n.y);const xmin=Math.min(...xs),xmax=Math.max(...xs),ymin=Math.min(...ys),ymax=Math.max(...ys);
    this.zoom=Math.min(1.6,Math.max(.015,Math.min(Math.max(80,this.width-160)/Math.max(200,xmax-xmin),Math.max(80,this.height-130)/Math.max(180,ymax-ymin))));this.fitZoom=this.zoom;
    this.pan={x:this.width/2-(xmin+xmax)/2*this.zoom,y:this.height/2-(ymin+ymax)/2*this.zoom};this.manualView=false;this.transform();
  }
  scaleBy(factor,point={x:this.width/2,y:this.height/2}){const next=Math.min(12,Math.max(this.fitZoom*.25,this.zoom*factor));const ratio=next/this.zoom;this.pan.x=point.x-(point.x-this.pan.x)*ratio;this.pan.y=point.y-(point.y-this.pan.y)*ratio;this.zoom=next;this.manualView=true;this.transform()}
  transform(){this.scene.setAttribute('transform',`translate(${this.pan.x} ${this.pan.y}) scale(${this.zoom})`);this.svg.dataset.zoom=String(this.zoom);document.getElementById('zoom-value').textContent=Math.round(this.zoom/this.fitZoom*100)+'%';this.scheduleLabels()}
  resetView(){this.clearSelection();this.fit()}
  clearSelection(){this.selected=null;this.filter(this.query)}
  focusNode(id){this.selected=this.selected===id?null:id;this.filter(this.query)}
  filter(query){this.query=query;this.related=this.selected?new Set([this.selected,...this.adjacency.get(this.selected)]):null;
    for(const node of this.nodes){const active=(!query||node.name.toLowerCase().includes(query))&&(!this.related||this.related.has(node.id));const item=this.nodeElements.get(node.id);item.active=active;item.group.setAttribute('opacity',active?'1':'.13');item.circle.setAttribute('stroke',node.id===this.selected?'#253f77':'#fff');item.circle.setAttribute('stroke-width',node.id===this.selected?3:2)}
    for(const {line,from,to} of this.edgeElements){const matches=!query||this.byId.get(from.id).name.toLowerCase().includes(query)||this.byId.get(to.id).name.toLowerCase().includes(query);line.setAttribute('opacity',!matches?'.06':this.related?(from.id===this.selected||to.id===this.selected?'.85':'.06'):'.48')}
    const detail=document.getElementById('node-detail');detail.hidden=!this.selected;
    if(this.selected){const node=this.byId.get(this.selected);document.getElementById('node-title').textContent=node.name;document.getElementById('node-meta').textContent=this.categories[node.category].name+' · '+this.adjacency.get(node.id).size+' 个关联节点'}
    this.scheduleLabels();
  }
  scheduleLabels(){if(!this.frame&&!this.disposed)this.frame=requestAnimationFrame(()=>{this.frame=0;this.updateLabels()})}
  updateLabels(){
    if(this.disposed||!this.measured)return;
    const mobile=this.width<600,font=mobile?11:12,mode=document.getElementById('label-mode').value,grid=new BoxIndex(80),bounds={x:8,y:8,w:this.width-16,h:this.height-16};
    this.measure.font=`${font}px ${getComputedStyle(this.svg).fontFamily}`;
    const candidates=[];
    for(const node of this.nodes){const item=this.nodeElements.get(node.id),concept=isConcept(node),x=node.x*this.zoom+this.pan.x,y=node.y*this.zoom+this.pan.y;
      // Keep markers readable while allowing dense overviews to use smaller concept dots.
      const radius=concept?Math.max(3.2,Math.min(6,4.5+Math.log2(this.zoom/this.fitZoom)*.5)):Math.min(17,Math.max(10,node.symbolSize*.34));
      item.radius=radius;item.circle.setAttribute('r',radius/this.zoom);item.label.style.visibility='hidden';
      if(x+radius<0||y+radius<0||x-radius>this.width||y-radius>this.height)continue;
      if(item.active!==false)grid.add({x:x-radius-3,y:y-radius-3,w:radius*2+6,h:radius*2+6});
      const forced=node.id===this.selected||node.id===this.hovered||!!this.query&&node.name.toLowerCase().includes(this.query);
      if(item.active!==false&&(mode==='smart'||mode==='posts'&&!concept))candidates.push({node,item,x,y,radius,forced});
    }
    const svgRect=this.svg.getBoundingClientRect();
    for(const id of ['node-detail','zoom-tools']){const el=document.getElementById(id);if(el.hidden)continue;const rect=el.getBoundingClientRect();grid.add({x:rect.left-svgRect.left-5,y:rect.top-svgRect.top-5,w:rect.width+10,h:rect.height+10})}
    candidates.sort((a,b)=>(b.node.id===this.selected)-(a.node.id===this.selected)||Number(b.forced)-Number(a.forced)||Number(isConcept(a.node))-Number(isConcept(b.node))||this.adjacency.get(b.node.id).size-this.adjacency.get(a.node.id).size||a.node.id.localeCompare(b.node.id));
    let visible=0;
    for(const {node,item,x,y,radius,forced} of candidates){
      const widths=isConcept(node)?[forced?160:112]:[forced?200:156,108,72],maxLines=isConcept(node)?1:2,gap=radius+7;
      let box,lines,w,h;
      for(const maxWidth of widths){lines=this.wrapName(node.name,maxWidth,maxLines);w=Math.max(...lines.map(line=>this.measure.measureText(line).width))+8;h=lines.length*(font+4)+4;
        const positions=[{x:x-w/2,y:y+gap},{x:x-w/2,y:y-gap-h},{x:x+gap,y:y-h/2},{x:x-gap-w,y:y-h/2}];
        box=positions.map(p=>({...p,w,h})).find(p=>p.x>=bounds.x&&p.y>=bounds.y&&p.x+p.w<=bounds.x+bounds.w&&p.y+p.h<=bounds.y+bounds.h&&!grid.hits(p));if(box)break;
      }
      if(!box)continue;
      grid.add({x:box.x-2,y:box.y-2,w:box.w+4,h:box.h+4});
      const lineKey=lines.join('\n');if(item.lineKey!==lineKey){item.label.replaceChildren(...lines.map(line=>{const span=svgElement('tspan');span.textContent=line;return span}));item.lineKey=lineKey}
      item.label.setAttribute('font-size',font/this.zoom);item.label.setAttribute('font-weight',isConcept(node)?400:500);
      [...item.label.children].forEach((span,index)=>{span.setAttribute('x',(box.x+w/2-x)/this.zoom);span.setAttribute('y',(box.y+2+font+index*(font+4)-y)/this.zoom)});
      item.label.style.visibility='visible';visible++;
    }
    this.svg.dataset.visibleLabels=String(visible);document.getElementById('label-count').textContent=`${visible} / ${this.nodes.length} 个标签`;
    document.getElementById('foot').textContent=this.query?`匹配 ${this.nodes.filter(n=>n.name.toLowerCase().includes(this.query)).length} 个节点 · 清空搜索可查看全图`:this.selected?'已突出显示关联节点 · 点击空白处取消':'标签自动避让 · 放大查看更多 · 点击节点查看关联';
  }
  wrapName(name,maxWidth,maxLines){const letters=Array.from(name),lines=[];let line='';for(let i=0;i<letters.length;i++){const next=line+letters[i];if(this.measure.measureText(next).width>maxWidth&&line){lines.push(line);line='';if(lines.length===maxLines){let last=lines.pop();while(last&&this.measure.measureText(last+'…').width>maxWidth)last=Array.from(last).slice(0,-1).join('');lines.push(last+'…');return lines}}line+=letters[i]}if(line)lines.push(line);return lines.length?lines:[' '];}
  resize(){
    const rect=this.svg.getBoundingClientRect();if(!rect.width||!rect.height)return;
    const width=Math.max(1,rect.width),height=Math.max(1,rect.height),first=!this.measured;
    if(!first&&width===this.width&&height===this.height){this.scheduleLabels();return}
    const wasFitted=!this.manualView&&Math.abs(this.zoom/this.fitZoom-1)<.001;
    this.pan.x+=(width-this.width)/2;this.pan.y+=(height-this.height)/2;this.width=width;this.height=height;this.svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
    if(first){placeNodes(this.nodes,this.edges,width/height);for(const node of this.nodes)this.nodeElements.get(node.id).group.setAttribute('transform',`translate(${node.x} ${node.y})`);for(const edge of this.edgeElements){edge.line.setAttribute('x1',edge.from.x);edge.line.setAttribute('y1',edge.from.y);edge.line.setAttribute('x2',edge.to.x);edge.line.setAttribute('y2',edge.to.y)}this.measured=true;this.fit()}
    else if(wasFitted)this.fit();else this.transform();
  }
  dispose(){this.disposed=true;cancelAnimationFrame(this.frame);this.container.replaceChildren();document.getElementById('node-detail').hidden=true;document.getElementById('label-count').textContent='';}
}

function applySearch(){if(chart)chart.filter(document.getElementById('search').value.trim().toLowerCase())}
function renderGraph(data){
  if(!Array.isArray(data.nodes)||!Array.isArray(data.edges))throw new Error('图谱数据格式不正确');
  const legend=document.getElementById('legend');legend.replaceChildren();renderCount++;
  if(chart){chart.dispose();chart=null}
  if(!data.nodes.length){currentNodes=[];showState('知识图谱还是空的','采集笔记并入库后，笔记之间的联系会显示在这里。');msg.textContent='0 个节点 · 0 条连接';document.getElementById('foot').textContent='前往首页搜索并采集笔记';return}
  const categories=[],categoryMap=new Map();
  const nodes=data.nodes.map(n=>{const category=String(n.category||'未分类');if(!categoryMap.has(category)){categoryMap.set(category,categories.length);categories.push({name:category,itemStyle:{color:n.itemStyle?.color||'#7495c8'}})}return {...n,id:String(n.id),name:String(n.name||n.id),category:categoryMap.get(category),symbolSize:Math.min(52,Math.max(12,Number(n.symbolSize)||22))}});
  const ids=new Set(nodes.map(n=>n.id));const edges=data.edges.filter(e=>ids.has(String(e.source))&&ids.has(String(e.target))).map(e=>({...e,source:String(e.source),target:String(e.target)}));
  currentNodes=placeNodes(nodes,edges);currentCategories=categories;
  for(const category of categories){const item=document.createElement('span');item.className='leg';const dot=document.createElement('b');dot.style.background=category.itemStyle.color;item.append(dot,document.createTextNode(category.name));legend.append(item)}
  chart=new GraphCanvas(main,currentNodes,edges,categories);state.hidden=true;applySearch();
  msg.textContent=nodes.length+' 个节点 · '+edges.length+' 条连接';
}
async function refreshGraph(){
  if(refreshing){refreshAgain=true;return}refreshing=true;
  document.getElementById('refresh').disabled=true;
  try{
    const response=await fetch('/graph_viz.json',{cache:'no-cache',signal:AbortSignal.timeout(15000)});if(!response.ok)throw new Error('读取失败（'+response.status+'）');
    const version=response.headers.get('ETag');
    if(version&&version===graphVersion)return;
    const data=await response.json();renderGraph(data);graphVersion=version;main.dataset.renderCount=String(renderCount);
  }catch(error){if(!chart){showState('图谱暂时无法加载',error.message+'，点击“刷新数据”重试。',true)}else{msg.textContent='更新未完成，保留当前视图；可点击刷新重试。'}}
  finally{refreshing=false;document.getElementById('refresh').disabled=false;announceReady();if(refreshAgain){refreshAgain=false;refreshGraph()}}
}
document.getElementById('search').addEventListener('input',applySearch);
document.getElementById('refresh').addEventListener('click',refreshGraph);
document.getElementById('reset').addEventListener('click',()=>{if(chart)chart.resetView()});
document.getElementById('label-mode').addEventListener('change',()=>chart?.scheduleLabels());
document.getElementById('zoom-in').addEventListener('click',()=>chart?.scaleBy(1.3));
document.getElementById('zoom-out').addEventListener('click',()=>chart?.scaleBy(1/1.3));
document.getElementById('clear-selection').addEventListener('click',()=>chart?.clearSelection());
function resizeGraph(){if(chart)chart.resize()}
window.addEventListener('resize',resizeGraph);
window.addEventListener('message',event=>{if(event.origin!==location.origin||event.source!==parent)return;if(event.data?.type==='graph:show'){resizeGraph();refreshGraph()}if(event.data?.type==='graph:invalidate')refreshGraph();if(event.data?.type==='graph:resize')resizeGraph()});
if(parent!==window)parent.postMessage({type:'graph:shell'},location.origin);
refreshGraph();
