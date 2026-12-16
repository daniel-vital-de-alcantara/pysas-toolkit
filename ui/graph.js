/* Canvas-first graph editor and dependency runs through the Run stream engine. */
(function () {
  'use strict';
  const FORMAT='pysas-task-graph-2',WIDTH=264,HEIGHT=158;
  const CLIPBOARD_FORMAT='pysas-graph-clipboard-1';
  const geometry=globalThis.PySASGraphLayout||(typeof require==='function'?require('./graph-layout.js'):null);
  const clone=value=>JSON.parse(JSON.stringify(value));
  const E=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let serial=0;
  const identifier=prefix=>prefix+(globalThis.crypto?.randomUUID?.().replace(/-/g,'')||Date.now().toString(36)+'_'+(++serial));
  function source(){return {id:identifier('s_'),source_kind:'file',name:'Inline code',file:null,code:'',project:null,programs:[],mode:'whole',row_start:null,row_end:null,section:'',sections:[]};}
  function task(name='Untitled task',x=0,y=0){return {id:identifier('task_'),name,x,y,rows:[source()],export_html:true,export_tables:false,consolidate_tables:false};}
  function empty(shared={}){return {format:FORMAT,id:identifier('g_'),name:'Untitled graph',egp:null,connection_mode:'auto',server_program:'',workers:10,shared_work:{enabled:!!shared.enabled,path:shared.path||'',libref:shared.libref||'VDI'},viewport:{x:50,y:210,zoom:1},setup:[],nodes:[],edges:[]};}
  const isGraph=node=>node?.kind==='graph';
  function graphCard(name='Nested graph',x=0,y=0){const graph=empty();graph.name=name;graph.inherit_connection=true;graph.inherit_shared_work=true;return {id:identifier('graph_'),name,kind:'graph',x,y,rows:[],graph};}
  function levelAt(root,path=[]){let level=root;for(const id of path){const node=level.nodes.find(n=>n.id===id);if(!isGraph(node))throw Error('This nested graph no longer exists.');level=node.graph;}return level;}
  function* levels(root,path=[]){yield {graph:root,path};for(const n of root.nodes)if(isGraph(n))yield* levels(n.graph,[...path,n.id]);}
  function effectiveAt(root,path=[]){let current=root,context={...root};for(const id of path){current=levelAt(current,[id]);context={...current,...(current.inherit_connection!==false?{egp:context.egp,connection_mode:context.connection_mode,server_program:context.server_program}:{}),...(current.inherit_shared_work!==false?{shared_work:context.shared_work}:{})};}return context;}
  function order(model){const remaining=new Set(model.nodes.map(n=>n.id)),result=[];while(remaining.size){const ready=model.nodes.filter(n=>remaining.has(n.id)&&!model.edges.some(e=>e.to===n.id&&remaining.has(e.from)));if(!ready.length)throw Error('Circular dependency detected. Remove a link.');for(const n of ready){remaining.delete(n.id);result.push(n.id);}}return result;}
  function validate(model,depth=0,budget={cards:0,units:0,edges:0}){
    if(depth>8)throw Error('Graphs can be nested up to 8 levels deep.');
    if(!model||![FORMAT,'pysas-task-graph-1'].includes(model.format)||!Array.isArray(model.nodes)||!Array.isArray(model.setup)||!Array.isArray(model.edges))throw Error('Choose a PySAS task graph JSON.');
    if(model.nodes.length>200||model.setup.length>100||model.edges.length>2000)throw Error('A graph supports 200 tasks, 100 shared setup cards and 2,000 links.');
    if(typeof model.name!=='string'||!Number.isInteger(model.workers)||model.workers<1||model.workers>32)throw Error('Give the graph a name and choose 1 to 32 parallel tasks.');
    const ids=new Set(),sources=new Set();let units=0;
    for(const n of [...model.setup,...model.nodes]){
      if(!n||typeof n.id!=='string'||!/^[a-zA-Z0-9_-]{1,64}$/.test(n.id)||ids.has(n.id.toLowerCase()))throw Error('Every task and shared setup card needs a unique ID.');ids.add(n.id.toLowerCase());
      if(++budget.cards>1000)throw Error('Use at most 1,000 cards across all graph levels.');
      if(n.kind&&!['task','graph'].includes(n.kind))throw Error('Choose a task card or a graph card.');
      if(isGraph(n)){if(model.setup.includes(n))throw Error('Shared setup cannot contain graph cards.');if(n.rows?.length)throw Error('Graph cards contain a graph, not source rows.');validate(n.graph,depth+1,budget);}
      if(typeof n.name!=='string'||n.name.length>120||!Array.isArray(n.rows))throw Error('Each task needs a name and ordered source cards.');
      if(!Number.isFinite(n.x)||!Number.isFinite(n.y)||Math.abs(n.x)>100000||Math.abs(n.y)>100000)throw Error('Canvas positions must be within 100,000.');
      for(const r of n.rows){if(!r||!['file','inline','egp'].includes(r.source_kind)||!Array.isArray(r.programs))throw Error('Invalid task source.');for(const unit of [r,...r.programs]){if(!unit.id||sources.has(unit.id))throw Error('Source IDs must be unique across tasks.');sources.add(unit.id);}units+=r.source_kind==='egp'?r.programs.length:1;}
    }
    budget.units+=units;budget.edges+=model.edges.length;
    if(budget.units>1000||budget.edges>5000)throw Error('Use at most 1,000 source programs and 5,000 links across all graph levels.');
    const tasks=new Set(model.nodes.map(n=>n.id)),pairs=new Set();
    for(const edge of model.edges){if(!edge||!tasks.has(edge.from)||!tasks.has(edge.to)||edge.from===edge.to)throw Error('Link different task cards. Shared setup applies to every task without arrows.');const key=JSON.stringify([edge.from,edge.to]);if(pairs.has(key))throw Error('This dependency already exists.');pairs.add(key);}
    order(model);return model;
  }
  function link(model,from,to){const next=clone(model);next.edges.push({from,to});validate(next);return next;}
  function remove(model,id){const next=clone(model);next.nodes=next.nodes.filter(n=>n.id!==id);next.setup=next.setup.filter(n=>n.id!==id);next.edges=next.edges.filter(e=>e.from!==id&&e.to!==id);return next;}
  function related(model,ids,direction='upstream',recursive=true){
    const valid=new Set(model.nodes.map(n=>n.id)),found=new Set(ids.filter(id=>valid.has(id))),queue=[...found];
    for(let i=0;i<queue.length;i++)for(const e of model.edges){const from=direction==='downstream'?e.from:e.to,to=direction==='downstream'?e.to:e.from;if(from===queue[i]&&!found.has(to)){found.add(to);if(recursive)queue.push(to);}}
    return model.nodes.filter(n=>found.has(n.id)).map(n=>n.id);
  }
  const arrange=model=>geometry.arrange(model),align=(model,ids,kind)=>geometry.align(model,ids,kind);
  function nearest(nodes,id,key){const current=nodes.find(n=>n.id===id);if(!current)return nodes[0]?.id;const horizontal=['ArrowLeft','ArrowRight'].includes(key),sign=['ArrowLeft','ArrowUp'].includes(key)?-1:1;return nodes.filter(n=>n!==current&&((horizontal?n.x-current.x:n.y-current.y)*sign)>0).sort((a,b)=>{const score=n=>Math.abs(horizontal?n.x-current.x:n.y-current.y)+2*Math.abs(horizontal?n.y-current.y:n.x-current.x);return score(a)-score(b);})[0]?.id||id;}
  function duplicate(model,key){const next=clone(model),original=[...next.nodes,...next.setup].find(n=>n.id===key);if(!original)return next;const copy=clone(original);copy.id=identifier('task_');copy.name=(copy.name+' copy').slice(0,120);copy.x+=45;copy.y+=45;if(isGraph(copy)){for(const {graph} of levels(copy.graph))graph.id=identifier('g_');copy.graph.name=copy.name;}for(const r of copy.rows){r.id=identifier('s_');for(const p of r.programs)p.id=identifier('p_');}(next.setup.includes(original)?next.setup:next.nodes).push(copy);return next;}
  function clean(model){const next=clone(model),ref=value=>value?{path:value.path,name:value.name,sha256:value.sha256,...(value.origin_path?{origin_path:value.origin_path}:{})}:null;for(const {graph} of levels(next)){graph.format=FORMAT;graph.egp=ref(graph.egp);for(const n of [...graph.setup,...graph.nodes])for(const r of n.rows){delete r.analysis;delete r.local_path;r.file=ref(r.file);r.project=ref(r.project);for(const p of r.programs)p.file=ref(p.file);}}return next;}
  function copyCards(model,ids){
    const picked=new Set(ids);
    const nodes=model.nodes.filter(node=>picked.has(node.id));
    const setup=model.setup.filter(node=>picked.has(node.id));
    if(!nodes.length&&!setup.length)return '';
    const edges=model.edges.filter(edge=>picked.has(edge.from)&&picked.has(edge.to));
    return JSON.stringify({format:CLIPBOARD_FORMAT,graph:clean({...empty(),nodes,setup,edges})});
  }
  function readCards(text){
    if(!text?.includes(CLIPBOARD_FORMAT))return null;
    let payload;
    try{payload=JSON.parse(text);}catch(_){throw Error('The copied PySAS cards could not be read.');}
    if(payload?.format!==CLIPBOARD_FORMAT)return null;
    const graph=validate(payload.graph);
    if(!graph.nodes.length&&!graph.setup.length)throw Error('The clipboard has no graph cards.');
    return graph;
  }
  function placeCards(root,path,fragment,point){
    const inserted=clone(fragment);
    for(const {graph} of levels(inserted)){
      const ids=new Map();
      graph.id=identifier('g_');
      for(const node of [...graph.nodes,...graph.setup]){
        const id=identifier(isGraph(node)?'graph_':'task_');
        ids.set(node.id,id);
        node.id=id;
        for(const row of node.rows){
          row.id=identifier('s_');
          for(const program of row.programs)program.id=identifier('p_');
        }
      }
      graph.edges=graph.edges.map(({from,to})=>({from:ids.get(from),to:ids.get(to)}));
    }

    const candidate=clone(root),target=levelAt(candidate,path);
    if(inserted.nodes.length){
      const xs=inserted.nodes.map(node=>node.x),ys=inserted.nodes.map(node=>node.y);
      const left=Math.min(...xs),top=Math.min(...ys),right=Math.max(...xs),bottom=Math.max(...ys);
      let dx,dy;
      for(let offset=0;offset<=225;offset+=45){
        dx=Math.round(Math.max(-100000-left,Math.min(100000-right,point.x-left+offset)));
        dy=Math.round(Math.max(-100000-top,Math.min(100000-bottom,point.y-top+offset)));
        const occupied=inserted.nodes.some(node=>target.nodes.some(other=>
          Math.abs(node.x+dx-other.x)<35&&Math.abs(node.y+dy-other.y)<35));
        if(!occupied)break;
      }
      for(const node of inserted.nodes){node.x+=dx;node.y+=dy;}
    }
    target.nodes.push(...inserted.nodes);
    target.setup.push(...inserted.setup);
    target.edges.push(...inserted.edges);
    validate(candidate);
    return inserted;
  }
  function edgePath(a,b,nodes=[],lane=0){return geometry.route(a,b,nodes,lane).path;}
  function fitView(nodes,width,height){if(!nodes.length)return {x:50,y:210,zoom:1};const left=Math.min(...nodes.map(n=>n.x)),top=Math.min(...nodes.map(n=>n.y)),right=Math.max(...nodes.map(n=>n.x+WIDTH)),bottom=Math.max(...nodes.map(n=>n.y+HEIGHT)),zoom=Math.max(.25,Math.min(1.2,(width-80)/(right-left),(height-90)/(bottom-top)));return {x:(width-(right-left)*zoom)/2-left*zoom,y:200+(height-(bottom-top)*zoom)/2-top*zoom,zoom};}
  function criticalPath(graph,path,elapsedFor){
    if(!graph.nodes.length)return null;
    const prerequisites=new Map(graph.nodes.map(node=>[node.id,[]]));
    for(const {from,to} of graph.edges)prerequisites.get(to).push(from);
    const durations=new Map(),totals=new Map();
    function finish(id){
      if(totals.has(id))return totals.get(id);
      const parents=prerequisites.get(id).map(finish),elapsed=durations.get(id);
      const total=elapsed+Math.max(0,...parents);
      totals.set(id,total);
      return total;
    }
    for(const node of graph.nodes){
      const branch=[...path,node.id];
      const elapsed=isGraph(node)?criticalPath(node.graph,branch,elapsedFor):elapsedFor(branch);
      if(!Number.isFinite(elapsed)||elapsed<0)return null;
      durations.set(node.id,elapsed);
    }
    return Math.max(...graph.nodes.map(node=>finish(node.id)));
  }
  const relativeTime=new Intl.RelativeTimeFormat(undefined,{numeric:'auto'});
  function runAge(finished,now){
    const elapsed=Math.max(0,now-finished);
    for(const [unit,seconds] of [['year',31536000],['month',2592000],['day',86400],['hour',3600],['minute',60]]){
      if(elapsed>=seconds)return relativeTime.format(-Math.floor(elapsed/seconds),unit);
    }
    return 'Just now';
  }
  class History{constructor(){this.before=[];this.after=[];}push(model){this.before.push(clone(model));while(this.before.length>30||this.before.length>1&&JSON.stringify(this.before).length>24*1024*1024)this.before.shift();this.after=[];}undo(model){if(!this.before.length)return model;this.after.push(clone(model));return this.before.pop();}redo(model){if(!this.after.length)return model;this.before.push(clone(model));return this.after.pop();}}
  const helpers={FORMAT,WIDTH,HEIGHT,source,task,empty,isGraph,graphCard,levelAt,levels,effectiveAt,validate,order,link,remove,related,arrange,align,nearest,duplicate,clean,copyCards,readCards,placeCards,edgePath,fitView,criticalPath,runAge,History};
  globalThis.PySASGraph={helpers};if(typeof module!=='undefined')module.exports=helpers;
  if(typeof document==='undefined'||!document.getElementById('graph-canvas'))return;
  const $=id=>document.getElementById(id),host=()=>globalThis.PySASGraphHost,cards=()=>globalThis.PySASSourceCards;
  const history=new History(),editors=new Map();let documentRoot=empty(),trail=[],model=documentRoot,snapshot=null,selected=null,selectedEdge=null,linkFrom=null,drawer=null,dirty=false,filename='',editRevision=0,generation=0,opened=false,activePage=false;
  let selection=new Set(),focusedNode=null,lastRun=null,historyKey='',contextPoint=null;
  const histories=new Map();
  const autoClickCard=$('graph-auto-click'),autoClickPad=$('graph-auto-click-pad');
  const autoClickStatus=$('graph-auto-click-status'),autoClickCount=$('graph-auto-click-count');
  let autoClickTimer=null,autoClickPoint=null,clicks=0,autoClickPending=false;
  let gesture=null,ignoreClick=false,loading=false,graphLoad=null,lastGroup='',lastEdit=0,pendingImport=null,connectionToken=0,connectionState='idle',connectionError='',setupCollapsed=false,setupDrag=null,refreshShared=false;
  const getTask=key=>[...model.setup,...model.nodes].find(n=>n.id===(key||selected));
  const isSetup=key=>model.setup.some(n=>n.id===key);
  const copySelection=()=>isSetup(selected)?[selected]:[...selection];
  function message(text,bad=false,target='graph-status'){const e=$(target);e.textContent=text;e.hidden=!text;e.classList.toggle('is-error',bad);}
  function before(key=''){const now=Date.now(),group=JSON.stringify(trail)+key;if(!key||group!==lastGroup||now-lastEdit>700)history.push(documentRoot);lastGroup=group;lastEdit=now;}
  function changed(){dirty=true;editRevision++;updateStatus();}
  function change(fn,key=''){before(key);fn();changed();renderCanvas();renderSetup();renderDependencies();}
  const editorKey=(id,path=trail)=>JSON.stringify([...path,id]);
  function taskIssues(n,path=trail,forRun=false){
    if(!n.name.trim())return ['Give this task a name.'];
    if(isGraph(n)){
      if(!n.graph.nodes.length)return ['Add tasks to the inner graph.'];
      return [...n.graph.setup,...n.graph.nodes].flatMap(child=>taskIssues(child,[...path,n.id],forRun).map(error=>child.name+': '+error));
    }
    if(!n.rows.length)return ['Add a source card.'];
    if(n.export_tables&&n.consolidate_tables&&snapshot?.openpyxl===false)return ['Install openpyxl to combine exported tables.'];
    const editor=editors.get(editorKey(n.id,path));
    return editor?editor.issues(forRun):n.rows.flatMap((r,i)=>cards().rowIssues(r,forRun).map(error=>`Source ${i+1}: ${error}`));
  }
  function pending(){return loading||!!graphLoad||[...editors.values()].some(editor=>editor.busy());}
  function setGraphLoad(text){
    $('graph-loading-text').textContent=text;
    $('graph-loading').hidden=!text;
    $('graph-nodes').setAttribute('aria-busy',String(!!text));
  }
  function beginGraphLoad(text){
    const job={};
    graphLoad=job;
    setGraphLoad(text);
    updateStatus();
    return job;
  }
  function endGraphLoad(job){
    if(job!==graphLoad)return;
    graphLoad=null;
    setGraphLoad('');
    updateStatus();
  }
  const activeRun=command=>['RUNNING','STOPPING'].includes(command.status);
  const activeTask=task=>['PENDING','RUNNING','CANCELLING'].includes(task.status);
  function runs(){return (snapshot?.commands||[]).filter(c=>c.action==='task-graph'&&c.graph_id===documentRoot.id).sort((a,b)=>b.started-a.started);}
  const scopeIds=target=>target==null?null:Array.isArray(target)?target:[target];
  const isPrefix=(prefix,path)=>prefix.length<=path.length&&prefix.every((value,i)=>value===path[i]);
  const pathsOverlap=(a,b)=>isPrefix(a,b)||isPrefix(b,a);
  const cardTasks=command=>Object.entries(command.tasks||{}).filter(([, task])=>task.kind!=='preparation');
  const taskPath=(key,task)=>task.node_path||[key];
  function runScope(command){
    if(command.graph_preparing_paths)return command.graph_preparing_paths;
    const path=command.graph_run_path||[];
    const ids=command.graph_task_ids|| (command.graph_task_id?[command.graph_task_id]:null);
    return ids?ids.map(id=>[...path,id]):[path];
  }
  function activeTaskPaths(command){
    const leaves=cardTasks(command).filter(([, task])=>task.kind!=='graph');
    return leaves.length?leaves.filter(([, task])=>activeTask(task)).map(([key,task])=>taskPath(key,task)):runScope(command);
  }
  function selectedTaskPaths(nodes,path){
    return nodes.flatMap(node=>{
      const branch=[...path,node.id];
      return isGraph(node)&&node.graph.nodes.length?selectedTaskPaths(node.graph.nodes,branch):[branch];
    });
  }
  function historyForCards(){
    if(!activePage||!snapshot?.token||!model.nodes.length){historyKey='';return [];}
    const cards=[...levels(model,trail)].flatMap(({graph,path})=>graph.nodes
      .filter(node=>path.length===trail.length||!isGraph(node))
      .map(node=>({path:[...path,node.id],name:node.name,kind:isGraph(node)?'graph':'task'})));
    const request={graph_id:documentRoot.id,cards};
    const key=historyKey=JSON.stringify(request);
    let entry=histories.get(key);
    if(!entry){
      entry={cards:[],next:0,waiting:false};histories.set(key,entry);
      if(histories.size>30)histories.delete(histories.keys().next().value);
    }
    if(!entry.waiting&&Date.now()>=entry.next){
      entry.waiting=true;
      setTimeout(async()=>{
        try{
          if(!activePage||historyKey!==key)return;
          const result=await host().request('/api/task-graph-history',request);
          entry.cards=result.cards||[];
          entry.next=Date.now()+(result.loading?800:15000);
        }catch(_){entry.next=Date.now()+15000;}
        finally{
          entry.waiting=false;
          if(activePage&&historyKey===key&&!globalThis.PySASKeys?.active)updateStatus();
        }
      },100);
    }
    return entry.cards;
  }
  function visibleRunTasks(activity){
    const visible=new Map(),timings=new Map();
    function rememberTiming(path,elapsed,finished){
      const key=JSON.stringify(path);
      if(!timings.has(key)||finished>timings.get(key).finished)timings.set(key,{elapsed,finished});
    }
    for(const command of activity){
      const tasks=cardTasks(command);
      for(const [key,task] of tasks){
        const path=taskPath(key,task);
        if(!isPrefix(trail,path))continue;
        if(path.length===trail.length+1)add(path.at(-1),task,command);
        else if(path.length>trail.length+1&&task.kind!=='graph'&&task.status==='SUCCESS'&&task.reused_elapsed==null){
          const finished=task.finished??(task.started!=null&&task.elapsed!=null?
            task.started+Math.max(0,task.elapsed-(task.elapsed_base||0)):command.started);
          rememberTiming(path,task.elapsed,finished);
        }
      }
      if(command.graph_card_scope&&command.graph_run_path?.length===trail.length+1&&isPrefix(trail,command.graph_run_path)){
        add(command.graph_run_path.at(-1),{...command,kind:'graph'},command);
      }
      if(!tasks.length&&(command.preparing||command.graph_preparing_paths)){
        const scopes=runScope(command);
        for(const node of model.nodes){
          if(scopes.some(path=>pathsOverlap(path,[...trail,node.id]))){
            add(node.id,{status:command.status==='STOPPING'?'CANCELLING':command.status,
              started:command.started,elapsed:command.elapsed,message:command.message,preparing:command.preparing},command);
          }
        }
      }
    }
    function add(id,task,command){
      const live=activeRun(command)&&activeTask(task);
      const previous=visible.get(id);
      const result=(live&&task.path?task:null)||previous?.result||(task.path?task:null);
      const timestamp=task.finished??(task.started!=null&&task.elapsed!=null?task.started+task.elapsed:command.started);
      const success=task.status==='SUCCESS'&&task.path&&task.reused_elapsed==null&&timestamp>(previous?.success?.finished||0)?
        {...task,finished:timestamp,match:'card'}:previous?.success;
      if(!previous||(live&&!previous.live))visible.set(id,{task,live,result,success,timestamp});
      else Object.assign(previous,{result,success});
    }
    for(const past of historyForCards()){
      if(past.path.length!==trail.length+1){
        if(past.success?.match==='card')rememberTiming(past.path,past.success.elapsed,past.success.finished);
        continue;
      }
      const id=past.path.at(-1),current=visible.get(id)||{};
      const latest=past.latest;
      const showLatest=latest&&!current.live&&latest.finished>(current.timestamp||0);
      const success=(!current.success||past.success?.match==='card'&&past.success.finished>current.success.finished)?past.success:current.success;
      visible.set(id,{...current,task:showLatest?latest:current.task,result:(showLatest?latest:current.result)||success,success});
    }
    for(const node of model.nodes){
      if(!isGraph(node))continue;
      const elapsed=criticalPath(node.graph,[...trail,node.id],path=>timings.get(JSON.stringify(path))?.elapsed);
      if(elapsed!==null)visible.set(node.id,{...visible.get(node.id),criticalElapsed:elapsed});
    }
    return visible;
  }
  function activeReservations(activity){return activity.filter(activeRun).flatMap(activeTaskPaths);}
  function inspectCard(id){
    const path=visibleRunTasks(runs()).get(id)?.result?.path;
    if(path)host().inspectPath(path);
  }
  function successMarkup(success){
    const date=new Date(success.finished*1000),valid=Number.isFinite(date.getTime());
    const title=(success.match==='name'?'Matched by task name':'Last successful run')+(valid?' · '+date.toLocaleString():'');
    const time=valid?`<time datetime="${E(date.toISOString())}">${E(runAge(success.finished,snapshot?.now??Date.now()/1000))}</time>`:'';
    return `<span class="taskgraph-card-result" title="${E(title)}">${host().badge('SUCCESS','Last success')} ${host().timer(success)} ${time}</span>`;
  }
  function continuationCard(id,submissions=visibleRunTasks(runs())){
    const entry=submissions.get(id),task=entry?.task;
    return snapshot?.windows&&isGraph(getTask(id))&&!entry?.live&&task?.path&&['FAILED','CANCELLED'].includes(task.status)?task:null;
  }
  async function continueCard(id){
    const task=continuationCard(id);
    if(!task)return;
    try{
      const path=[...trail,id];
      await host().startRun({path:task.path,mode:'graph-continue'},{endpoint:'/api/rerun',name:task.name||getTask(id).name,
        action:'task-graph',overview:false,graphRun:{graph_id:documentRoot.id,graph_run_path:path,graph_card_scope:true,
          graph_preparing_paths:[path],elapsed_base:task.elapsed||0}});
    }catch(e){message(e.message,true);}
  }
  function stoppableRun(activity){
    return activity.find(command=>activeRun(command)&&!command.client_only&&activeTaskPaths(command).some(path=>pathsOverlap(path,trail)));
  }
  function runIssues(target=null,reservations=activeReservations(runs())){
    const issues=[];if(!snapshot?.windows)issues.push('SAS execution requires Windows with Enterprise Guide.');
    const ids=scopeIds(target),selectedTasks=ids?model.nodes.filter(n=>ids.includes(n.id)):model.nodes;
    if(!selectedTasks.length)issues.push(ids?'Select tasks to run.':'Add a task to run.');
    for(let i=0;i<=trail.length;i++)for(const n of levelAt(documentRoot,trail.slice(0,i)).setup)for(const error of taskIssues(n,trail.slice(0,i),true))issues.push(n.name+': '+error);
    for(const n of selectedTasks)for(const error of taskIssues(n,trail,true))issues.push(n.name+': '+error);
    function connections(nodes,path){const context=effectiveAt(documentRoot,path);for(const n of nodes){if(isGraph(n))connections(n.graph.nodes,[...path,n.id]);else if(!context.egp||context.egp.source_error)issues.push(n.name+': '+(context.egp?.source_error||'choose a ready connection EGP in Graph settings.'));}}
    connections(selectedTasks,trail);
    if(connectionState==='loading')issues.push('Wait for the connection EGP to finish loading.');
    const paths=selectedTaskPaths(selectedTasks,trail);
    if(reservations.some(active=>paths.some(path=>pathsOverlap(active,path))))issues.push('One of these tasks is already running, preparing, or queued in another run.');
    return issues;
  }
  async function runGraph(target=null){
    if(pending())return;
    try{
      validate(documentRoot);
      const [issue]=runIssues(target);
      if(issue)throw Error(issue);
      closeMenus();
      message('');
      const ids=scopeIds(target),isSelection=Array.isArray(target),path=[...trail];
      const name=[documentRoot.name,...path.map((id,i)=>taskAt(id,path.slice(0,i)).name)].join(' / ');
      const runName=ids===null?name:isSelection?`${name} · ${ids.length} selected ${ids.length===1?'card':'cards'}`:name+' · '+getTask(target).name;
      const tasks=ids===null?model.nodes:model.nodes.filter(node=>ids.includes(node.id));
      const graphRun={graph_id:documentRoot.id,graph_run_path:path,graph_task_ids:ids,
        graph_task_id:typeof target==='string'?target:null,graph_preparing_paths:selectedTaskPaths(tasks,path)};
      const request={action:'task-graph',graph:clean(documentRoot)};
      if(path.length)request.graph_path=path;
      if(isSelection)request.task_ids=ids;
      else if(target!==null)request.task_id=target;
      await host().startRun(request,{name:runName,overview:false,graphRun});
    }catch(e){message(e.message,true);}
  }
  async function refreshSources(){
    if(pending())return;const current=generation,sent=editRevision;loading=true;updateStatus();message('Reading sources and sections…',false,'graph-file-status');
    try{const result=await host().request('/api/task-graph-refresh',{graph:clean(documentRoot)});if(current!==generation)return;if(sent!==editRevision||[...editors.values()].some(e=>e.busy())){message('Sources checked. The draft changed while loading; refresh again to keep your newer edits.',false,'graph-file-status');return;}
      for(const editor of editors.values())editor.destroy();editors.clear();documentRoot=validate(result.graph);model=levelAt(documentRoot,trail);renderCanvas();renderSetup();if(drawer==='task'&&getTask())fillTask(getTask());
      const missing=[...levels(documentRoot)].some(({graph})=>graph.egp?.source_error||[...graph.setup,...graph.nodes].some(n=>n.rows.some(r=>r.source_kind==='file'?r.file?.source_error:r.source_kind==='egp'&&(r.project?.source_error||r.programs.some(p=>p.source_error)))));
      message(missing?'Some sources could not be read. Check the indicated cards and connections.':'Sources and sections refreshed.',missing,'graph-file-status');
    }catch(e){if(current===generation)message(e.message,true,'graph-file-status');}finally{if(current===generation){loading=false;updateStatus();}}
  }
  function updateStatus(){
    const activity=runs().filter(command=>runScope(command).some(path=>pathsOverlap(path,trail)));
    const reservations=activeReservations(activity),submittedTasks=visibleRunTasks(activity),busy=pending();
    renderNavigation();
    $('graph-title').textContent=model.name||'Untitled graph';$('graph-save-state').textContent=dirty?'● Unsaved changes':filename||'New graph';
    $('graph-counts').textContent=`${model.nodes.length} task${model.nodes.length===1?'':'s'} · ${model.edges.length} link${model.edges.length===1?'':'s'}`;
    $('graph-save').disabled=busy;$('graph-undo').disabled=!history.before.length;$('graph-redo').disabled=!history.after.length;$('graph-connect').disabled=!model.nodes.some(n=>n.id===selected);$('graph-connect').classList.toggle('is-active',!!linkFrom);
    for(const id of ['graph-load','graph-child-restore'])$(id).disabled=!!graphLoad;
    const errors=runIssues(null,reservations),taskErrors=selected?runIssues(selected,reservations):[];
    $('graph-run').hidden=drawer==='task';$('graph-run').disabled=busy||!!errors.length;$('graph-run').title=errors[0]||'Run tasks after all their prerequisites succeed';
    $('graph-run-task').disabled=busy||isSetup(selected)||!selected||!!taskErrors.length;$('graph-run-task').title=taskErrors[0]||'Run only this card, including shared setup';
    const selectionErrors=runIssues([...selection],reservations);$('graph-run-selected').disabled=busy||!!selectionErrors.length;$('graph-run-selected').title=selectionErrors[0]||'Run exactly the selected tasks, respecting dependencies inside the selection';
    $('graph-context-menu').querySelector('[data-graph-context="copy"]').disabled=!copySelection().length;
    $('graph-context-menu').querySelector('[data-graph-context="paste"]').disabled=!!graphLoad;
    $('graph-context-count').textContent=isSetup(selected)?'Shared setup card':selection.size+' selected task'+(selection.size===1?'':'s');
    const outside=new Set(model.edges.filter(e=>selection.has(e.to)&&!selection.has(e.from)).map(e=>e.from));
    const note=$('graph-context-menu').querySelector('.taskgraph-context-note');note.textContent=outside.size?`${outside.size} unselected prerequisite${outside.size===1?' is':'s are'} assumed available. Add dependencies to include them.`:'Shared setup included. Only selected tasks run.';
    for(const button of $('graph-context-menu').querySelectorAll('[data-graph-related],[data-graph-context="delete"]'))button.disabled=!selection.size;
    $('graph-context-menu').querySelector('[data-graph-context="edit"]').disabled=selection.size!==1;
    $('graph-context-menu').querySelector('[data-graph-context="open"]').hidden=selection.size!==1||!isGraph(getTask([...selection][0]));
    const single=selection.size===1?[...selection][0]:null;
    $('graph-context-menu').querySelector('[data-graph-context="inspect"]').hidden=!single||!submittedTasks.get(single)?.result;
    $('graph-context-menu').querySelector('[data-graph-context="continue"]').hidden=!single||!continuationCard(single,submittedTasks);
    $('graph-selection-count').textContent=selection.size?selection.size+' selected task'+(selection.size===1?'':'s'):'Use Space or Shift + click to select cards';
    for(const button of document.querySelectorAll('[data-graph-align]'))button.disabled=selection.size<(button.dataset.graphAlign==='horizontal'||button.dataset.graphAlign==='vertical'?3:2);
    const current=stoppableRun(activity);
    $('graph-stop').hidden=!current;$('graph-stop').disabled=current?.status==='STOPPING';
    $('graph-stop').textContent=current?.status==='STOPPING'?'Stopping…':current?.graph_task_id?'Stop card':current?.graph_task_ids?.length?'Stop selection':'Stop graph';
    $('graph-stop').title=current?`Stop ${current.name||'this run'}`:'';
    lastRun=activity.find(command=>!command.client_only)?.id||null;
    $('graph-inspect-run').hidden=!lastRun;
    $('graph-canvas-hint').textContent=linkFrom?`Choose the task that must wait for ${getTask(linkFrom)?.name}. Escape cancels.`:
      'Arrows focus · Space selects · Ctrl + arrows move · Alt + arrows pan · Ctrl + C / V copies and pastes · Esc clears · Shift + F10 opens actions';
    const nodesById=new Map(model.nodes.map(node=>[node.id,node]));
    for(const element of $('graph-nodes').children){
      const n=nodesById.get(element.dataset.graphNode);
      if(!n)continue;
      const errors=taskIssues(n),reading=editors.get(editorKey(n.id))?.busy();
      const entry=submittedTasks.get(n.id),submitted=entry?.task,success=entry?.success,state=element.querySelector('.taskgraph-node-status');
      if(isGraph(n))showGraphTiming(element,n.graph,entry?.criticalElapsed);
      element.querySelector('[data-inspect-card]').hidden=!entry?.result;
      element.classList.toggle('needs-definition',!!errors.length);
      element.classList.toggle('task-running',submitted?.status==='RUNNING');
      element.classList.toggle('task-preparing',!!submitted?.preparing&&submitted.status==='RUNNING');
      element.classList.toggle('task-failed',!!submitted&&/FAIL|ERROR|LOST|TIMED_OUT|BLOCK/.test(submitted.status));
      let html='';
      if(submitted&&!(submitted.status==='SUCCESS'&&success)){
        const label=submitted.preparing&&submitted.status==='RUNNING'?'Preparing run':null;
        html=`<span class="taskgraph-card-result">${host().badge(submitted.status,label)} ${host().timer(submitted)}</span>`;
        state.title=submitted.progress||submitted.message||'Status of the submitted card';
      }else if(!submitted&&(!success||errors.length||reading)){
        html=reading?'◌ Reading source…':errors.length?'○ Needs definition':'✓ Defined';
        state.title=errors[0]||'';
      }else state.title='';
      if(success)html+=successMarkup(success);
      if(state.dataset.markup!==html){state.innerHTML=html;state.dataset.markup=html;}
      state.classList.toggle('ready',!submitted&&!success&&!errors.length&&!reading);
    }
    for(const n of model.setup){const element=$('graph-setup-list').querySelector(`[data-graph-setup="${n.id}"]`);if(element)element.querySelector('.taskgraph-setup-state').textContent=editors.get(editorKey(n.id))?.busy()?'◌':taskIssues(n).length?'○':'✓';}
    const context=effectiveAt(documentRoot,trail),inherited=trail.length&&model.inherit_connection!==false;
    $('graph-connection-summary').textContent=connectionState==='loading'?'Reading project…':context.egp?(inherited?'Parent · ':model.connection_mode==='auto'?'Automatic · ':'')+context.egp.name:'Choose later';
    $('graph-inheritance-options').hidden=!trail.length;$('graph-inherit-connection').checked=model.inherit_connection!==false;$('graph-inherit-work').checked=model.inherit_shared_work!==false;
    for(const id of ['graph-auto-connection','graph-browse-connection','graph-server-program'])$(id).disabled=!!inherited;
    $('graph-shared-work').disabled=!!trail.length&&model.inherit_shared_work!==false;
    $('graph-save-level').hidden=!trail.length;$('graph-save-level').disabled=busy;$('graph-save').textContent=trail.length?'Save full graph JSON…':'Save JSON…';
    $('graph-add-graph').disabled=trail.length>=8;
    if(drawer==='task'&&getTask()){$('graph-task-consolidate').disabled=!getTask().export_tables;}
  }
  function camera(){const v=model.viewport;$('graph-world').style.transform=`translate(${v.x}px, ${v.y}px) scale(${v.zoom})`;$('graph-zoom-reset').textContent=Math.round(v.zoom*100)+'%';$('graph-canvas').style.setProperty('--graph-grid-x',v.x+'px');$('graph-canvas').style.setProperty('--graph-grid-y',v.y+'px');$('graph-canvas').style.setProperty('--graph-grid-size',24*v.zoom+'px');}
  function renderEdges(){const nodes=new Map(model.nodes.map(n=>[n.id,n]));$('graph-edges').innerHTML='<defs><marker id="taskgraph-arrow" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto"><path d="M0,0 L8,4.5 L0,9" fill="currentColor"/></marker></defs>'+model.edges.map((e,i)=>`<path class="taskgraph-edge ${selectedEdge?.from===e.from&&selectedEdge?.to===e.to?'selected':''}" d="${edgePath(nodes.get(e.from),nodes.get(e.to),model.nodes,i)}" data-graph-edge="${i}" marker-end="url(#taskgraph-arrow)" tabindex="0" role="button" aria-label="${E(nodes.get(e.from).name+' is required by '+nodes.get(e.to).name)}"><title>${E(nodes.get(e.from).name+' → '+nodes.get(e.to).name)}</title></path>`).join('')+(gesture?.kind==='link'?`<path class="taskgraph-edge taskgraph-edge-preview" d="${edgePath(getTask(gesture.from),{x:gesture.worldX,y:gesture.worldY-HEIGHT/2})}"/>`:'');}
  function graphDescription(graph){return `${graph.nodes.length} cards · ${graph.edges.length} links`;}
  function showGraphTiming(element,graph,elapsed){
    const summary=element.querySelector('.taskgraph-source-summary');
    const description=graphDescription(graph);
    const markup=elapsed==null?description+' · Double-click to open':
      'Critical path '+host().timer({status:'SUCCESS',elapsed})+' · '+description;
    if(summary.dataset.markup===markup)return;
    summary.innerHTML=markup;
    summary.dataset.markup=markup;
    summary.title=elapsed==null?description+' · Double-click to open':
      'Critical path: longest dependency chain using the latest successful time for each task. It can span separate attempts.';
  }
  function renderCanvas(){
    const focus=document.activeElement?.closest('[data-graph-node]')?.dataset.graphNode;
    if(!model.nodes.some(n=>n.id===focusedNode))focusedNode=null;
    $('graph-nodes').innerHTML=model.nodes.map(n=>{const group=isGraph(n),errors=taskIssues(n),description=group?graphDescription(n.graph)+' · Double-click to open':n.rows.map(cards().summary).join(' → '),parents=model.edges.filter(e=>e.to===n.id).length;
      return `<article class="taskgraph-node ${group?'taskgraph-group':''} ${selection.has(n.id)?'selected':''} ${linkFrom===n.id?'link-source':''}" data-graph-node="${E(n.id)}"><button type="button" class="taskgraph-port input-port" data-port="in" aria-label="Make ${E(n.name)} depend on another task" title="Prerequisite input"></button><button type="button" class="taskgraph-node-main" data-graph-focus tabindex="${(focusedNode||model.nodes[0]?.id)===n.id?'0':'-1'}" aria-pressed="${selection.has(n.id)}"><small>${group?'◇ GRAPH · '+n.graph.nodes.length+' CARD'+(n.graph.nodes.length===1?'':'S'):'TASK · '+n.rows.length+' SOURCE'+(n.rows.length===1?'':'S')}</small><strong>${E(n.name||'Untitled task')}</strong><span class="taskgraph-source-summary" title="${E(description)}">${E(description||'Add code to this task')}</span><span class="taskgraph-node-status ${errors.length?'':'ready'}">${errors.length?'○ Needs definition':'✓ Defined'}</span></button><div class="taskgraph-node-footer"><span>${parents?parents+' prerequisite'+(parents===1?'':'s'):'Starts when ready'}</span><div><button type="button" data-edit-task="${E(n.id)}">${group?'Edit':'Edit task ↗'}</button>${group?`<button type="button" data-open-graph="${E(n.id)}">Open graph ↗</button>`:''}<button type="button" data-inspect-card hidden aria-label="Inspect ${E(n.name)}">Inspect ↗</button></div></div><button type="button" class="taskgraph-port output-port" data-port="out" aria-label="Link from ${E(n.name)} to a dependent task" title="Drag to a dependent task, or click to link"></button></article>`;}).join('');
    for(const n of model.nodes){const element=$('graph-nodes').querySelector(`[data-graph-node="${n.id}"]`);element.style.left=n.x+'px';element.style.top=n.y+'px';}
    $('graph-empty').hidden=!!model.nodes.length;renderEdges();camera();updateStatus();if(focus)$('graph-nodes').querySelector(`[data-graph-node="${focus}"] [data-graph-focus]`)?.focus({preventScroll:true});
  }
  function renderSetup(){const inherited=trail.flatMap((_,i)=>levelAt(documentRoot,trail.slice(0,i)).setup.map(n=>n.name));$('graph-inherited-setup').hidden=!inherited.length;$('graph-inherited-setup').textContent=inherited.length?'Inherited setup runs first: '+inherited.join(' → '):'';const list=$('graph-setup-list');$('graph-setup-count').textContent=model.setup.length;$('graph-setup-strip').classList.toggle('is-empty',!model.setup.length);$('graph-setup-strip').classList.toggle('is-collapsed',setupCollapsed);$('graph-toggle-setup').setAttribute('aria-expanded',String(!setupCollapsed));list.innerHTML=model.setup.length?model.setup.map((n,i)=>`<button class="taskgraph-setup-card ${selected===n.id?'selected':''}" data-key-row data-graph-setup="${E(n.id)}" draggable="true" type="button"><span class="taskgraph-setup-number">${i+1}</span><span><strong>${E(n.name||'Shared setup')}</strong><small title="${E(n.rows.map(cards().summary).join(' → '))}">${E(n.rows.map(cards().summary).join(' → ')||'Add setup code')}</small></span><span class="taskgraph-setup-state">${taskIssues(n).length?'○':'✓'}</span></button>`).join(''):'<button type="button" class="taskgraph-setup-empty" data-add-setup>＋ Add libraries, macros or parameters</button>';globalThis.PySASKeys?.refreshLists();}
  function renderDependencies(){const n=getTask();if(!n||drawer!=='task')return;const setup=isSetup(n.id);$('graph-dependencies').hidden=setup;$('graph-output-options').hidden=setup||isGraph(n);$('graph-setup-order').hidden=!setup;
    if(setup){const index=model.setup.indexOf(n);$('graph-setup-earlier').disabled=index===0;$('graph-setup-later').disabled=index===model.setup.length-1;return;}
    const incoming=model.edges.filter(e=>e.to===n.id);$('graph-node-dependencies').innerHTML=incoming.length?incoming.map(e=>`<div class="taskgraph-dependency-row"><span>${E(getTask(e.from).name)}</span><button type="button" class="subtle" data-remove-link="${E(e.from)}" aria-label="Remove prerequisite ${E(getTask(e.from).name)}">×</button></div>`).join(''):'<p class="hint">No prerequisites. Shared setup still applies.</p>';
    const current=$('graph-prerequisite').value;$('graph-prerequisite').innerHTML='<option value="">Choose a prerequisite…</option>'+model.nodes.filter(other=>other!==n&&!incoming.some(e=>e.from===other.id)).map(other=>`<option value="${E(other.id)}">${E(other.name)}</option>`).join('');$('graph-prerequisite').value=current;
  }
  function taskAt(id,path=trail){try{return [...levelAt(documentRoot,path).setup,...levelAt(documentRoot,path).nodes].find(n=>n.id===id);}catch(_){return null;}}
  function editorFor(n){const path=[...trail],key=editorKey(n.id,path);if(editors.has(key))return editors.get(key);const root=document.createElement('div'),editor=cards().create(root,{rows:()=>taskAt(n.id,path)?.rows||[],request:(...args)=>host().request(...args),token:()=>snapshot?.token,nativeBrowse:()=>!!snapshot?.windows,connection:()=>effectiveAt(documentRoot,path).egp,before:group=>before(key+'-'+group),change:()=>{changed();renderCanvas();renderSetup();},status:()=>updateStatus()});editors.set(key,editor);return editor;}
  function renderNavigation(){
    $('graph-breadcrumbs').hidden=!trail.length;const parts=[documentRoot.name,...trail.map((id,i)=>levelAt(documentRoot,trail.slice(0,i)).nodes.find(n=>n.id===id).name)];
    const html=parts.map((name,i)=>i===parts.length-1?`<span aria-current="page">${E(name)}</span>`:`<button type="button" data-key-row data-graph-level="${i}">${E(name)}</button><span aria-hidden="true">›</span>`).join('');
    if($('graph-level-path').innerHTML!==html){$('graph-level-path').innerHTML=html;globalThis.PySASKeys?.refreshLists();}
  }
  function navigate(path,highlight=null){
    try{
      const next=levelAt(documentRoot,path);
      closeMenus();
      discardGesture();
      trail=[...path];
      model=next;
      focusedNode=highlight;
      selected=highlight;
      selection=new Set(highlight?[highlight]:[]);
      selectedEdge=null;
      linkFrom=null;
      ignoreClick=false;
      hideDrawer();
      if(connectionState!=='loading')connectionState=effectiveAt(documentRoot,trail).egp?'ready':'idle';
      renderCanvas();
      renderSetup();
      if(highlight)focusNode(highlight);
      else $('graph-canvas').focus({preventScroll:true});
      if(!trail.length&&!model.egp&&connectionState!=='loading'&&activePage)loadConnection();
    }catch(e){message(e.message,true);}
  }
  function enterGraph(id){
    const node=getTask(id);
    if(!isGraph(node))return;
    const origin=model,path=[...trail,id];
    if(graphLoad){navigate(path);return;}
    closeMenus();
    const job=beginGraphLoad(`Opening ${node.name}…`);
    // Give the browser a frame to paint the indicator before a large redraw.
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      try{
        if(graphLoad===job&&model===origin&&getTask(id)===node)navigate(path);
      }finally{endGraphLoad(job);}
    }));
  }
  async function replaceInner(load){
    const path=[...trail],id=selected,target=getTask(),current=generation,sent=editRevision;if(!isGraph(target)||loading||graphLoad)return;
    const report=(text,bad=false)=>{let visible=false;try{visible=model===levelAt(documentRoot,path)&&selected===id&&drawer==='task';}catch(_){}message(text,bad,visible?'graph-child-status':'graph-status');};
    const job=beginGraphLoad(`Loading a copy into ${target.name}…`);
    report('Reading graph copy…');
    try{const result=await load();if(current!==generation)return;if(sent!==editRevision||gesture?.moved||taskAt(id,path)!==target)throw Error('The graph changed while loading. Your edits were kept; choose the copy again.');
      const child=clone(result.graph);for(const {graph} of levels(child))graph.id=identifier('g_');child.inherit_connection=true;child.inherit_shared_work=true;
      const name=/^Graph \d+$/.test(target.name)?child.name:target.name;child.name=name;
      const candidate=clone(documentRoot),node=[...levelAt(candidate,path).nodes].find(n=>n.id===id);node.graph=child;node.name=name;validate(candidate);
      before();for(const [key,editor] of editors){const keys=JSON.parse(key);if(keys.length>path.length+1&&[...path,id].every((value,i)=>keys[i]===value)){editor.destroy();editors.delete(key);}}
      target.graph=child;target.name=name;if(trail.length>path.length&&[...path,id].every((value,i)=>trail[i]===value)){let next=[...trail];try{levelAt(documentRoot,next);}catch(_){next=[...path,id];}navigate(next);}changed();renderCanvas();if(model===levelAt(documentRoot,path)&&drawer==='task'&&selected===id)fillTask(target);report('Independent graph copy ready. Open it to edit the inner canvas.');
    }catch(e){if(current===generation)report(e.message,true);}finally{endGraphLoad(job);}
  }
  async function saveLevel(){
    if(!trail.length||pending())return;const copy=clean(model),context=effectiveAt(documentRoot,trail);
    for(const {graph} of levels(copy))graph.id=identifier('g_');for(const key of ['egp','connection_mode','server_program','shared_work'])copy[key]=clone(context[key]);delete copy.inherit_connection;delete copy.inherit_shared_work;
    await saveDefinition(copy,{copy:true});
  }
  function openDrawer(kind,key){closeMenus();drawer=kind;$('graph-drawer').hidden=false;$('page-graph').classList.add('drawer-open');$('graph-settings-panel').hidden=kind!=='settings';$('graph-task-panel').hidden=kind!=='task';$('graph-edge-panel').hidden=kind!=='edge';
    if(kind==='settings'){const context=effectiveAt(documentRoot,trail);$('graph-drawer-eyebrow').textContent=trail.length?'INNER GRAPH':'GRAPH';$('graph-drawer-title').textContent='Graph settings';$('graph-name').value=model.name;$('graph-workers').value=model.workers;$('graph-server-program').value=context.server_program;$('graph-shared-work').checked=context.shared_work.enabled;$('graph-shared-info').textContent=context.shared_work.path?`${context.shared_work.libref} · ${context.shared_work.path}`:'Configure the server path in shared WORK settings.';$('graph-connection-options').open=!context.egp;$('graph-name').focus();}
    if(kind==='task'){select(key);if(!getTask())return;fillTask(getTask(),true);$('graph-task-name').focus();}
    if(kind==='edge'){$('graph-drawer-eyebrow').textContent='DEPENDENCY';$('graph-drawer-title').textContent='Prerequisite → dependent';$('graph-edge-label').textContent=getTask(selectedEdge.from).name+' → '+getTask(selectedEdge.to).name;$('graph-remove-edge').focus();}
    updateStatus();
  }
  function fillTask(n,refresh=false){
    const setup=isSetup(n.id),group=isGraph(n);$('graph-task-panel').dataset.task=n.id;$('graph-drawer-eyebrow').textContent=setup?'SHARED SETUP':group?'GRAPH CARD':'TASK';$('graph-drawer-title').textContent=setup?'Before every task':group?'Nested graph':'Task definition';$('graph-task-name').value=n.name;
    $('graph-task-context').textContent=setup?'Prepended before every task, including inner tasks in graph cards.':group?'All inner tasks must succeed before this card releases downstream work.':'Sources run together in this order as one task. Dependency arrows connect whole tasks.';
    $('graph-group-panel').hidden=!group;$('graph-task-sources').hidden=group;
    if(!group){
      const editor=editorFor(n);
      $('graph-task-sources').replaceChildren(editor.root);
      if(refresh)editor.refreshFiles();
    }
    $('graph-run-task').parentElement.hidden=setup;$('graph-run-task').textContent=group?'Run this graph only ↗':'Run this task only ↗';
    if(!group)for(const [id,key] of [['graph-task-html','export_html'],['graph-task-tables','export_tables'],['graph-task-consolidate','consolidate_tables']])$(id).checked=n[key];
    renderDependencies();
  }
  function hideDrawer(){
    drawer=null;
    $('graph-drawer').hidden=true;
    $('page-graph').classList.remove('drawer-open');
  }
  function closeDrawer(){hideDrawer();updateStatus();focusCanvas();}
  function drawSelection(){
    const tabStop=focusedNode||model.nodes[0]?.id;
    for(const element of $('graph-nodes').children){
      const id=element.dataset.graphNode,pressed=selection.has(id);
      element.classList.toggle('selected',pressed);
      element.classList.toggle('link-source',linkFrom===id);
      const button=element.querySelector('[data-graph-focus]');
      button.tabIndex=id===tabStop?0:-1;
      button.setAttribute('aria-pressed',String(pressed));
    }
    for(const element of $('graph-setup-list').querySelectorAll('[data-graph-setup]')){
      element.classList.toggle('selected',element.dataset.graphSetup===selected);
    }
  }
  function focusNode(id){
    const button=$('graph-nodes').querySelector(`[data-graph-node="${id}"] [data-graph-focus]`);
    if(!button)return;
    focusedNode=id;
    drawSelection();
    button.focus({preventScroll:true});
  }
  function select(key,focus=false,additive=false){
    const wasEdge=!!selectedEdge;
    selectedEdge=null;
    if(isSetup(key)){
      selected=key;
      selection.clear();
    }else{
      focusedNode=key;
      if(additive){
        if(selection.has(key))selection.delete(key);
        else selection.add(key);
      }else selection=new Set(key?[key]:[]);
      selected=selection.has(key)?key:[...selection].at(-1)||null;
    }
    if(wasEdge){if(drawer==='edge')hideDrawer();renderEdges();}
    if(drawer==='task'){
      if(!selected)hideDrawer();
      else if($('graph-task-panel').dataset.task!==selected)fillTask(getTask(),true);
    }
    drawSelection();
    updateStatus();
    if(focus)focusNode(key);
  }
  function focusCanvas(){
    const id=[focusedNode,selected,model.nodes[0]?.id].find(key=>model.nodes.some(node=>node.id===key));
    if(id)focusNode(id);
    else $('graph-canvas').focus({preventScroll:true});
  }
  function addTask(setup=false,parent=null,group=false){if(group&&trail.length>=8){message('Graphs can be nested up to 8 levels deep.',true);return;}if([...levels(documentRoot)].reduce((sum,level)=>sum+level.graph.nodes.length+level.graph.setup.length,0)>=1000){message('Use at most 1,000 cards across all graph levels.',true);return;}if((setup?model.setup.length:model.nodes.length)>=(setup?100:200)){message('This graph has reached its card limit.',true);return;}const v=model.viewport,rect=$('graph-canvas').getBoundingClientRect(),visibleWidth=(rect.width||1100)-(drawer?460:0),index=model.nodes.length;let x=Math.max(-19500,Math.min(19500,(Math.max(180,visibleWidth/2)-v.x)/v.zoom-WIDTH/2)),y=Math.max(-19500,Math.min(19500,(Math.max(270,(rect.height||800)/2)-v.y)/v.zoom-HEIGHT/2));if(parent){x=parent.x+WIDTH+110;y=parent.y;}else if(model.nodes.some(n=>Math.abs(n.x-x)<45&&Math.abs(n.y-y)<45)){x+=35*(index%4+1);y+=35*(index%4+1);}const n=group?graphCard('Graph '+(model.nodes.length+1),x,y):task(setup?'Shared setup '+(model.setup.length+1):'Task '+(model.nodes.length+1),x,y);change(()=>{model[setup?'setup':'nodes'].push(n);if(parent)model.edges.push({from:parent.id,to:n.id});});openDrawer('task',n.id);}
  function copyMessage(count){
    message(count===1?'Card copied.':count+' cards copied.');
  }
  async function copyFromMenu(){
    const ids=copySelection(),text=copyCards(model,ids);
    if(!text)return;
    try{
      await navigator.clipboard.writeText(text);
      copyMessage(ids.length);
    }catch(_){message('Clipboard access was blocked. Press Ctrl+C to copy the selected cards.',true);}
  }
  function pastePoint(){
    const rect=canvas.getBoundingClientRect(),width=(rect.width||1100)-(drawer?460:0);
    const point=worldPoint({clientX:rect.left+Math.max(180,width/2),clientY:rect.top+Math.max(270,(rect.height||800)/2)});
    return {x:point.x-WIDTH/2,y:point.y-HEIGHT/2};
  }
  async function pasteCards(fragment,owner,point){
    if(!activePage||model!==owner||graphLoad)return;
    const job=beginGraphLoad('Pasting graph cards…');
    try{
      const {graph}=await host().request('/api/task-graph-refresh',{graph:fragment});
      if(job!==graphLoad||!activePage||model!==owner)return;
      const inserted=placeCards(documentRoot,trail,graph,point);
      const ids=inserted.nodes.map(node=>node.id);
      change(()=>{
        model.nodes.push(...inserted.nodes);
        model.setup.push(...inserted.setup);
        model.edges.push(...inserted.edges);
        selection=new Set(ids);
        focusedNode=ids[0]||null;
        selected=focusedNode||inserted.setup[0].id;
        selectedEdge=null;
        linkFrom=null;
        hideDrawer();
      });
      if(focusedNode)focusNode(focusedNode);
      else $('graph-setup-list').querySelector(`[data-graph-setup="${selected}"]`)?.focus({preventScroll:true});
      const count=ids.length+inserted.setup.length;
      message(count===1?'Card pasted.':count+' cards pasted.');
    }catch(e){if(job===graphLoad&&model===owner)message(e.message,true);}
    finally{endGraphLoad(job);}
  }
  async function pasteFromMenu(){
    const owner=model,point=contextPoint||pastePoint();
    let text;
    try{text=await navigator.clipboard.readText();}
    catch(_){message('Clipboard access was blocked. Press Ctrl+V on the graph to paste.',true);return;}
    if(!activePage||model!==owner)return;
    try{
      const fragment=readCards(text);
      if(fragment)await pasteCards(fragment,owner,point);
      else message('Copy a PySAS graph card first.',true);
    }catch(e){message(e.message,true);}
  }
  function connect(from,to){try{link(model,from,to);change(()=>model.edges.push({from,to}));linkFrom=null;select(to);renderCanvas();message(`${getTask(to).name} now waits for ${getTask(from).name}.`);}catch(e){message(e.message,true);}}
  function deleteTask(all=false){if(!selected&&!selection.size)return;const keys=all&&selection.size?[...selection]:[selected];change(()=>{model.nodes=model.nodes.filter(n=>!keys.includes(n.id));model.setup=model.setup.filter(n=>!keys.includes(n.id));model.edges=model.edges.filter(e=>!keys.includes(e.from)&&!keys.includes(e.to));});for(const [key,editor] of editors){const path=JSON.parse(key);if(path.slice(0,trail.length).every((id,i)=>id===trail[i])&&keys.includes(path[trail.length])){editor.destroy();editors.delete(key);}}selection.clear();selected=null;selectedEdge=null;linkFrom=null;closeDrawer();renderCanvas();renderSetup();}
  function reset(next,openedFilename=''){
    validate(next);
    closeMenus();
    generation++;
    connectionToken++;
    for(const editor of editors.values())editor.destroy();
    editors.clear();
    documentRoot=next;
    trail=[];
    model=documentRoot;
    loading=false;
    graphLoad=null;
    setGraphLoad('');
    selected=null;
    focusedNode=null;
    selection.clear();
    selectedEdge=null;
    linkFrom=null;
    discardGesture();
    dirty=false;
    filename=openedFilename;
    editRevision++;
    lastGroup='';
    pendingImport=null;
    $('graph-use-import').hidden=true;
    hideDrawer();
    history.before=[];
    history.after=[];
    message('',false,'graph-file-status');
    connectionState=model.egp?'ready':'idle';
    renderCanvas();
    renderSetup();
    if(!model.egp&&activePage)loadConnection();
  }
  function restoreHistory(next){const beforeStack=history.before,afterStack=history.after,path=[...trail];reset(next,filename);history.before=beforeStack;history.after=afterStack;dirty=true;let valid=[];for(const id of path){try{levelAt(documentRoot,[...valid,id]);valid.push(id);}catch(_){break;}}navigate(valid);updateStatus();}
  async function saveDefinition(graph,{copy=false}={}){
    if(pending())return;
    const current=generation,sentRevision=editRevision;
    try{
      validate(graph);loading=true;updateStatus();message('Saving graph JSON…',false,'graph-file-status');
      const result=await host().saveGraphFile(graph,{current:()=>current===generation});
      if(current!==generation)return;
      if(!result){message('',false,'graph-file-status');return;}
      const newer=editRevision!==sentRevision;
      if(!copy){filename=result.name;dirty=newer;}
      const status=(result.download?'Download started for ':'Saved ')+result.name+'.';
      message(status+(copy?' This copy includes this level’s setup.':newer?' Newer edits are still unsaved.':''),false,'graph-file-status');
    }
    catch(e){if(current===generation)message(e.message,true,'graph-file-status');}
    finally{if(current===generation){loading=false;updateStatus();}}
  }
  async function loadConnection(path='',automatic=true){
    const token=++connectionToken,current=generation,owner=model,ownerPath=[...trail];connectionState='loading';connectionError='';updateStatus();$('graph-connection-status').textContent='Reading available EGP metadata…';
    try{const result=await cards().background((...args)=>host().request(...args),{kind:'connection',path});if(current!==generation||token!==connectionToken||levelAt(documentRoot,ownerPath)!==owner)return;
      const edited=!!(owner.nodes.length||owner.setup.length||filename||!automatic);if(edited)before('connection-'+JSON.stringify(ownerPath));owner.egp=result.egp;owner.connection_mode=automatic?'auto':'chosen';connectionState=result.egp?'ready':'missing';if(edited)changed();else updateStatus();
      if(owner===model){$('graph-connection-options').open=!result.egp;$('graph-connection-status').textContent=result.egp?'Project available. No SAS session was started.':'No usable EGP found. You can keep designing and choose one later.';}
    }catch(e){if(current===generation&&token===connectionToken){connectionState='error';connectionError=e.message;if(owner===model){$('graph-connection-status').textContent=e.message;$('graph-connection-options').open=true;}}}updateStatus();
  }
  function fit(){const rect=$('graph-canvas').getBoundingClientRect();model.viewport=fitView(model.nodes,Math.max(300,(rect.width||1100)-(drawer?480:0)),Math.max(150,(rect.height||800)-260));changed();camera();}
  function zoomTo(value,x,y){const canvas=$('graph-canvas').getBoundingClientRect(),v=model.viewport,next=Math.max(.25,Math.min(2,value)),centerX=x??Math.max(100,((canvas.width||1100)-(drawer?480:0))/2),centerY=y??(canvas.height||800)/2;v.x=centerX-(centerX-v.x)*next/v.zoom;v.y=centerY-(centerY-v.y)*next/v.zoom;v.zoom=next;changed();camera();}
  function closeMenus(except=null){
    for(const menu of $('page-graph').querySelectorAll('[data-keytip-menu]'))if(menu!==except&&!menu.contains(except))menu.open=false;
    if(except!==$('graph-context-menu'))$('graph-context-menu').hidden=true;
    if(!except)globalThis.PySASKeys?.hide();
  }
  function positionPanel(panel,anchor=null,x=0,y=0){
    const width=panel.getBoundingClientRect().width||240,height=panel.getBoundingClientRect().height||panel.scrollHeight||300,left=$('page-graph').getBoundingClientRect().left+8;
    if(anchor){const rect=anchor.querySelector('summary').getBoundingClientRect(),nested=anchor.parentElement.closest('[data-keytip-menu]');x=nested?rect.right+5:rect.left;y=nested?rect.top:rect.bottom+5;if(x+width>innerWidth-8&&nested)x=rect.left-width-5;}
    panel.style.left=Math.max(left,Math.min(innerWidth-width-8,x))+'px';panel.style.top=Math.max(8,Math.min(innerHeight-height-8,y))+'px';
  }
  function positionMenus(){
    for(const menu of $('page-graph').querySelectorAll('[data-keytip-menu][open]')){
      const panel=menu.querySelector(':scope > .taskgraph-menu-panel');
      if(panel)positionPanel(panel,menu);
    }
  }
  function openMenu(menu){
    closeMenus(menu);menu.open=true;for(let parent=menu.parentElement.closest('[data-keytip-menu]');parent;parent=parent.parentElement.closest('[data-keytip-menu]'))parent.open=true;positionMenus();
  }
  function clearSelection(){
    selection.clear();
    selected=null;
    selectedEdge=null;
    linkFrom=null;
    hideDrawer();
    closeMenus();
    drawSelection();
    renderEdges();
    updateStatus();
    $('graph-canvas').focus({preventScroll:true});
  }
  function openContext(event,keyboard=false){
    event.preventDefault();
    const card=event.target.closest('[data-graph-node]');
    const setup=event.target.closest('[data-graph-setup]');
    const id=card?.dataset.graphNode||(keyboard&&!setup?focusedNode:null);
    if(setup)select(setup.dataset.graphSetup);
    else if(id&&(keyboard?!selection.size:!selection.has(id)))select(id);
    contextPoint=keyboard||setup?null:worldPoint(event);
    closeMenus();
    linkFrom=null;
    selectedEdge=null;
    drawSelection();
    renderEdges();
    updateStatus();
    const menu=$('graph-context-menu');
    menu.hidden=false;
    const rect=card?.getBoundingClientRect()||$('graph-canvas').getBoundingClientRect();
    positionPanel(menu,null,event.clientX||rect.left+30,event.clientY||rect.top+30);
    menu.querySelector('button:not(:disabled):not([hidden])')?.focus({preventScroll:true});
  }
  function stopAutoClick(){
    if(autoClickTimer!==null)clearInterval(autoClickTimer);
    autoClickTimer=null;
    autoClickPoint=null;
    autoClickPad.classList.remove('is-active');
    autoClickStatus.textContent=snapshot?.graph_auto_click?'Hover here to start':'Open the PySAS Windows app to use auto-click';
    autoClickStatus.removeAttribute('title');
  }
  function showAutoClick(open){
    stopAutoClick();
    autoClickCard.hidden=!open;
    $('graph-auto-click-toggle').setAttribute('aria-expanded',String(open));
    if(open){clicks=0;autoClickCount.textContent='0 Windows clicks';}
  }
  function canAutoClick(){
    return snapshot?.graph_auto_click&&activePage&&!autoClickCard.hidden&&autoClickPoint&&!document.hidden&&document.hasFocus()&&
      autoClickPad.contains(document.elementFromPoint(autoClickPoint.x,autoClickPoint.y));
  }
  function startAutoClick(event){
    if(event.pointerType!=='mouse'||event.buttons||autoClickTimer!==null)return;
    autoClickPoint={x:event.clientX,y:event.clientY};
    if(!canAutoClick()){autoClickPoint=null;return;}
    autoClickPad.classList.add('is-active');
    autoClickStatus.textContent='Windows click every 5 seconds';
    const timer=setInterval(async()=>{
      if(autoClickTimer!==timer)return;
      if(!canAutoClick()){stopAutoClick();return;}
      if(autoClickPending)return;
      const point=autoClickPoint;
      autoClickPending=true;
      try{
        const {ticket}=await host().request('/api/graph-auto-click',{});
        if(!ticket||autoClickTimer!==timer||autoClickPoint!==point||!canAutoClick())return;
        const result=await host().request('/api/graph-auto-click',{ticket});
        if(autoClickTimer!==timer||!result.clicked)return;
        clicks++;
        autoClickCount.textContent=clicks+(clicks===1?' Windows click':' Windows clicks');
        autoClickStatus.textContent=result.power_error?'Clicks active · keep-awake unavailable':'Windows click every 5 seconds';
        if(result.power_error)autoClickStatus.title=result.power_error;
        else autoClickStatus.removeAttribute('title');
      }catch(e){
        if(autoClickTimer===timer){stopAutoClick();autoClickStatus.textContent=e.message;}
      }finally{autoClickPending=false;}
    },5000);
    autoClickTimer=timer;
  }
  $('graph-auto-click-toggle').addEventListener('click',()=>showAutoClick(autoClickCard.hidden));
  $('graph-auto-click-close').addEventListener('click',()=>{showAutoClick(false);focusCanvas();});
  autoClickPad.addEventListener('pointerenter',startAutoClick);
  autoClickPad.addEventListener('pointermove',event=>{
    if(autoClickTimer!==null&&event.pointerType==='mouse')autoClickPoint={x:event.clientX,y:event.clientY};
  });
  autoClickPad.addEventListener('pointerleave',stopAutoClick);
  autoClickPad.addEventListener('pointercancel',stopAutoClick);
  autoClickPad.addEventListener('click',event=>event.stopPropagation());
  window.addEventListener('blur',stopAutoClick);
  window.addEventListener('pagehide',stopAutoClick);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopAutoClick();});

  function update(state,page){if(!state)return;snapshot=state;const previous=activePage;activePage=page==='graph';if(!activePage){if(previous){stopAutoClick();closeMenus();}return;}$('stream-local-files').innerHTML=(state.files||[]).filter(path=>/\.sas$/i.test(path)).map(path=>`<option value="${E(path)}"></option>`).join('');if(refreshShared){refreshShared=false;before('shared-work');model.shared_work={...state.shared_work,enabled:model.shared_work.enabled};changed();}if(!opened){opened=true;if(!model.egp)loadConnection();}if(!globalThis.PySASKeys?.active)updateStatus();}
  globalThis.PySASGraph={helpers,update,focusCanvas,openMenu};renderCanvas();renderSetup();
  $('graph-add-task').addEventListener('click',()=>addTask());$('graph-add-graph').addEventListener('click',()=>addTask(false,null,true));$('graph-start-adding').addEventListener('click',()=>addTask());$('graph-add-setup').addEventListener('click',()=>addTask(true));
  $('graph-show-settings').addEventListener('click',()=>openDrawer('settings'));$('graph-close-drawer').addEventListener('click',closeDrawer);
  $('graph-parent').addEventListener('click',()=>{if(trail.length){const id=trail.at(-1);navigate(trail.slice(0,-1),id);}});
  $('graph-level-path').addEventListener('click',event=>{const button=event.target.closest('[data-graph-level]');if(button){const depth=Number(button.dataset.graphLevel);navigate(trail.slice(0,depth),trail[depth]);}});
  $('graph-enter-group').addEventListener('click',()=>enterGraph(selected));
  $('graph-child-restore').addEventListener('click',()=>$('graph-child-import').click());
  $('graph-child-import').addEventListener('change',event=>{const file=event.target.files[0];event.target.value='';if(!file)return;replaceInner(()=>{if(!/\.json$/i.test(file.name)||file.size>128*1024*1024)throw Error('Choose a graph JSON up to 128 MB.');return cards().upload(file,'/api/task-graph-import',snapshot?.token,()=>{});});});
  $('graph-save-level').addEventListener('click',saveLevel);
  $('graph-toggle-setup').addEventListener('click',()=>{setupCollapsed=!setupCollapsed;renderSetup();});
  $('graph-setup-list').addEventListener('click',event=>{const button=event.target.closest('[data-graph-setup]');if(button)openDrawer('task',button.dataset.graphSetup);if(event.target.closest('[data-add-setup]'))addTask(true);});
  $('graph-setup-list').addEventListener('dragstart',event=>{const card=event.target.closest('[data-graph-setup]');if(!card)return;setupDrag=card.dataset.graphSetup;event.dataTransfer?.setData('text/plain',setupDrag);if(event.dataTransfer)event.dataTransfer.effectAllowed='move';});
  $('graph-setup-list').addEventListener('dragover',event=>{const target=event.target.closest('[data-graph-setup]');if(!setupDrag||!target)return;event.preventDefault();for(const e of $('graph-setup-list').children)e.classList.remove('setup-drop-before','setup-drop-after');const rect=target.getBoundingClientRect();target.classList.add(event.clientX>rect.left+rect.width/2?'setup-drop-after':'setup-drop-before');});
  $('graph-setup-list').addEventListener('drop',event=>{const target=event.target.closest('[data-graph-setup]');if(!setupDrag||!target)return;event.preventDefault();const from=getTask(setupDrag),to=getTask(target.dataset.graphSetup);if(from&&to&&from!==to)change(()=>{model.setup.splice(model.setup.indexOf(from),1);model.setup.splice(model.setup.indexOf(to)+(target.classList.contains('setup-drop-after')?1:0),0,from);});setupDrag=null;renderSetup();renderDependencies();});
  $('graph-setup-list').addEventListener('dragend',()=>{setupDrag=null;for(const e of $('graph-setup-list').children)e.classList.remove('setup-drop-before','setup-drop-after');});
  for(const [id,field] of [['graph-name','name'],['graph-server-program','server_program']])$(id).addEventListener('input',()=>{before(field);model[field]=$(id).value;if(field==='name'&&trail.length)taskAt(trail.at(-1),trail.slice(0,-1)).name=model.name;changed();});
  $('graph-workers').addEventListener('change',()=>{const value=Number($('graph-workers').value);if(!Number.isInteger(value)||value<1||value>32){message('Choose 1 to 32 parallel tasks.',true);return;}before('workers');model.workers=value;changed();});
  $('graph-task-name').addEventListener('input',()=>{const n=getTask();if(!n)return;before('name-'+n.id);n.name=$('graph-task-name').value;if(isGraph(n))n.graph.name=n.name;changed();renderCanvas();renderSetup();});
  for(const [id,key] of [['graph-task-html','export_html'],['graph-task-tables','export_tables'],['graph-task-consolidate','consolidate_tables']])$(id).addEventListener('change',()=>{const n=getTask();if(!n)return;before(key+'-'+n.id);n[key]=$(id).checked;changed();});
  $('graph-shared-work').addEventListener('change',()=>{before('shared-work');model.shared_work={...(snapshot?.shared_work||model.shared_work),enabled:$('graph-shared-work').checked};changed();});
  for(const [id,key] of [['graph-inherit-connection','inherit_connection'],['graph-inherit-work','inherit_shared_work']])$(id).addEventListener('change',()=>{if(!trail.length)return;before(key);model[key]=$(id).checked;connectionState=effectiveAt(documentRoot,trail).egp?'ready':'idle';changed();openDrawer('settings');if(key==='inherit_connection'&&!model[key]&&!model.egp)loadConnection();});
  $('graph-shared-settings').addEventListener('click',()=>{refreshShared=true;host().navigate('files');$('settings-shared-work').open=true;$('shared-work-path').focus();});
  $('graph-auto-connection').addEventListener('click',()=>loadConnection());
  $('graph-browse-connection').addEventListener('click',async()=>{
    if(!snapshot?.windows){$('graph-connection-upload').click();return;}
    const current=generation,owner=model,token=++connectionToken;
    connectionState='loading';updateStatus();
    $('graph-connection-status').textContent='Choose a connection EGP…';
    try{
      const result=await host().request('/api/task-graph-browse',{suffix:'.egp'});
      if(current!==generation||token!==connectionToken||owner!==model)return;
      if(result.file){await loadConnection(result.file.origin_path||result.file.path,false);return;}
      connectionState=model.egp?'ready':'idle';$('graph-connection-status').textContent='';updateStatus();
    }catch(e){if(current===generation&&token===connectionToken){connectionState='error';$('graph-connection-status').textContent=e.message;updateStatus();}}
  });
  $('graph-connection-upload').addEventListener('change',async event=>{const file=event.target.files[0];event.target.value='';if(!file)return;const current=generation,token=++connectionToken;connectionState='loading';updateStatus();try{if(!/\.egp$/i.test(file.name))throw Error('Choose an EGP file.');const ref=await cards().upload(file,'/api/upload?target=stream&name='+encodeURIComponent(file.name),snapshot?.token,text=>{if(current===generation&&token===connectionToken)$('graph-connection-status').textContent=text;});if(current===generation&&token===connectionToken)await loadConnection(ref.path,false);}catch(e){if(current===generation&&token===connectionToken){connectionState='error';$('graph-connection-status').textContent=e.message;updateStatus();}}});
  $('graph-connect').addEventListener('click',()=>{if(!selected||isSetup(selected))return;linkFrom=linkFrom===selected?null:selected;renderCanvas();focusCanvas();});
  $('graph-add-dependency').addEventListener('click',()=>{const from=$('graph-prerequisite').value;if(from&&selected)connect(from,selected);});
  $('graph-node-dependencies').addEventListener('click',event=>{const from=event.target.closest('[data-remove-link]')?.dataset.removeLink;if(from)change(()=>{model.edges=model.edges.filter(e=>e.from!==from||e.to!==selected);});});
  $('graph-remove-edge').addEventListener('click',()=>{if(!selectedEdge)return;const target=selectedEdge;change(()=>{model.edges=model.edges.filter(e=>e.from!==target.from||e.to!==target.to);});selectedEdge=null;closeDrawer();});
  for(const [id,step] of [['graph-setup-earlier',-1],['graph-setup-later',1]])$(id).addEventListener('click',()=>{const index=model.setup.findIndex(n=>n.id===selected),target=index+step;if(index>=0&&target>=0&&target<model.setup.length)change(()=>{[model.setup[index],model.setup[target]]=[model.setup[target],model.setup[index]];});});
  $('graph-remove-node').addEventListener('click',()=>deleteTask());
  $('graph-duplicate-task').addEventListener('click',()=>{const key=selected;change(()=>{const next=duplicate(model,key),list=isSetup(key)?next.setup:next.nodes;model[isSetup(key)?'setup':'nodes'].push(list.at(-1));});const copy=(isSetup(key)?model.setup:model.nodes).at(-1);openDrawer('task',copy.id);});
  $('graph-undo').addEventListener('click',()=>{if(history.before.length)restoreHistory(history.undo(documentRoot));});$('graph-redo').addEventListener('click',()=>{if(history.after.length)restoreHistory(history.redo(documentRoot));});
  $('graph-fit').addEventListener('click',fit);$('graph-arrange').addEventListener('click',()=>{change(()=>{const arranged=arrange(model);for(const n of model.nodes){const target=arranged.nodes.find(a=>a.id===n.id);n.x=target.x;n.y=target.y;}});fit();});
  $('graph-select-all').addEventListener('click',()=>{selection=new Set(model.nodes.map(n=>n.id));selectedEdge=null;if(!model.nodes.some(n=>n.id===selected))selected=model.nodes[0]?.id||null;renderCanvas();});
  $('graph-align-menu').addEventListener('click',event=>{const button=event.target.closest('[data-graph-align]');if(!button||button.disabled)return;change(()=>{const aligned=align(model,[...selection],button.dataset.graphAlign);for(const node of model.nodes){const target=aligned.nodes.find(n=>n.id===node.id);node.x=target.x;node.y=target.y;}});$('graph-align-menu').open=false;focusCanvas();});
  $('graph-run').addEventListener('click',()=>runGraph());$('graph-run-task').addEventListener('click',()=>runGraph(selected));
  $('graph-stop').addEventListener('click',async()=>{const command=stoppableRun(runs());if(!command)return;try{await host().request('/api/stop',{id:command.id});await host().refresh();}catch(e){message(e.message,true);}});
  $('graph-inspect-run').addEventListener('click',()=>{if(lastRun)host().inspect(lastRun);});
  $('graph-refresh-sources').addEventListener('click',refreshSources);
  $('graph-zoom-in').addEventListener('click',()=>zoomTo(model.viewport.zoom*1.2));$('graph-zoom-out').addEventListener('click',()=>zoomTo(model.viewport.zoom/1.2));$('graph-zoom-reset').addEventListener('click',()=>zoomTo(1));
  $('graph-save').addEventListener('click',()=>saveDefinition(clean(documentRoot)));
  $('graph-load').addEventListener('click',()=>{if(!dirty||confirm('Open another graph and replace this draft?'))$('graph-import').click();});
  $('graph-new').addEventListener('click',()=>{if(dirty&&!confirm('Start a new graph? Save this draft first if you want to keep it.'))return;reset(empty(snapshot?.shared_work));$('graph-file-menu').open=false;});
  async function replaceGraph(file){
    if(loading||graphLoad)return;
    const current=generation,sentRevision=editRevision;
    pendingImport=null;
    $('graph-use-import').hidden=true;
    message('');
    const job=beginGraphLoad(`Opening ${file.name}…`);
    function report(text,bad=false){
      message(text,bad,'graph-file-status');
      if(!$('graph-file-menu').open)message(text,bad);
    }
    try{
      if(file.size>128*1024*1024)throw Error('Graph JSON exceeds 128 MB.');
      const result=await cards().upload(file,'/api/task-graph-import',snapshot?.token,text=>{if(job===graphLoad)setGraphLoad(text);});
      if(current!==generation)return;
      if(sentRevision!==editRevision||gesture?.moved){
        pendingImport={graph:result.graph,name:file.name};
        $('graph-use-import').hidden=false;
        report('The graph is ready. Choose Use opened graph from File when you’re ready to replace this draft.');
        return;
      }
      reset(result.graph,file.name);
      if(activePage)canvas.focus({preventScroll:true});
    }catch(e){
      if(current===generation)report(e.message,true);
    }finally{endGraphLoad(job);}
  }
  $('graph-import').addEventListener('change',event=>{
    const file=event.target.files[0];
    event.target.value='';
    if(!file)return;
    replaceGraph(file);
  });
  $('graph-use-import').addEventListener('click',()=>{if(pendingImport)reset(pendingImport.graph,pendingImport.name);});
  $('graph-check').addEventListener('click',async()=>{try{validate(documentRoot);const current=generation,sent=editRevision;const result=await host().request('/api/task-graph-check',{graph:clean(documentRoot)});if(current!==generation||sent!==editRevision)return;const incomplete=[...levels(documentRoot)].reduce((sum,level)=>sum+[...level.graph.setup,...level.graph.nodes].filter(n=>!isGraph(n)&&taskIssues(n,level.path).length).length+level.graph.nodes.filter(n=>isGraph(n)&&!n.graph.nodes.length).length,0);message(`${result.nodes} cards · ${result.edges} dependencies · no cycles. ${incomplete?incomplete+' card(s) still need definition.':'All source cards are defined.'}`);}catch(e){message(e.message,true);}});
  const canvas=$('graph-canvas');
  for(const menu of $('page-graph').querySelectorAll('[data-keytip-menu]'))menu.querySelector('summary').addEventListener('click',event=>{event.preventDefault();const opened=menu.open;if(opened){menu.open=false;for(const child of menu.querySelectorAll('[data-keytip-menu]'))child.open=false;}else openMenu(menu);});
  $('page-graph').addEventListener('click',event=>{
    const menu=event.target.closest('button')?.closest('[data-keytip-menu]');
    if(menu&&menu.id!=='graph-file-menu'){
      closeMenus();
      focusCanvas();
    }
  });
  $('graph-context-menu').addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button||button.disabled)return;
    const relation=button.dataset.graphRelated,action=button.dataset.graphContext;closeMenus();
    if(button.id==='graph-run-selected'){runGraph([...selection]);return;}
    if(relation){selection=new Set(related(model,[...selection],relation==='downstream'?'downstream':'upstream',relation!=='direct'));renderCanvas();focusCanvas();}
    else if(action==='all'){$('graph-select-all').click();focusCanvas();}
    else if(action==='open')enterGraph([...selection][0]);else if(action==='edit')openDrawer('task',[...selection][0]);
    else if(action==='inspect')inspectCard([...selection][0]);else if(action==='continue')continueCard([...selection][0]);
    else if(action==='delete')deleteTask(true);
    else if(action==='copy'){focusCanvas();copyFromMenu();}
    else if(action==='paste'){focusCanvas();pasteFromMenu();}
  });
  document.addEventListener('pointerdown',event=>{if(!activePage)return;const keep=event.target.closest('[data-keytip-menu],#graph-context-menu,#graph-file-menu');closeMenus(keep);},true);
  function menuOwner(el){return el.matches('summary')&&el.parentElement?.hasAttribute('data-keytip-menu')?el.parentElement.parentElement.closest('[data-keytip-menu]'):el.closest('[data-keytip-menu]');}
  $('page-graph').addEventListener('keydown',event=>{
    if(globalThis.PySASKeys?.active||event.altKey||event.target.matches('input,textarea,select'))return;
    const context=event.target.closest('#graph-context-menu'),menu=context||menuOwner(event.target)||(event.target.matches('summary')&&event.target.parentElement.hasAttribute('data-keytip-menu')?event.target.parentElement:null);if(!menu||(!context&&!menu.open))return;
    const items=Array.from(menu.querySelectorAll('button,summary')).filter(el=>!el.disabled&&!el.hidden&&(context||menuOwner(el)===menu)),index=items.indexOf(event.target);let next=null;
    if(event.key==='ArrowDown')next=(index+1)%items.length;else if(event.key==='ArrowUp')next=(index-1+items.length)%items.length;else if(event.key==='Home')next=0;else if(event.key==='End')next=items.length-1;
    else if(event.key==='ArrowRight'&&event.target.matches('summary')){event.preventDefault();const child=event.target.parentElement;openMenu(child);Array.from(child.querySelectorAll('button,summary')).find(el=>!el.disabled&&menuOwner(el)===child)?.focus();return;}
    else if(event.key==='Escape'||event.key==='ArrowLeft'){event.preventDefault();event.stopPropagation();if(context){if(event.key==='Escape')clearSelection();else{closeMenus();canvas.focus({preventScroll:true});}}else{menu.open=false;for(const child of menu.querySelectorAll('[data-keytip-menu]'))child.open=false;menu.querySelector('summary').focus();}return;}
    if(next!==null&&items.length){event.preventDefault();event.stopPropagation();items[next].focus();}
  });
  canvas.addEventListener('contextmenu',event=>openContext(event));
  $('graph-setup-list').addEventListener('contextmenu',event=>{
    if(event.target.closest('[data-graph-setup]'))openContext(event);
  });
  canvas.addEventListener('focusin',event=>{
    if(!event.target.matches('[data-graph-focus]'))return;
    const id=event.target.closest('[data-graph-node]').dataset.graphNode;
    if(focusedNode!==id){focusedNode=id;drawSelection();}
  });
  canvas.addEventListener('click',event=>{
    if(ignoreClick){ignoreClick=false;return;}
    const edge=event.target.closest('[data-graph-edge]');
    if(edge){
      selectedEdge=model.edges[Number(edge.dataset.graphEdge)];
      selected=null;
      selection.clear();
      linkFrom=null;
      drawSelection();
      renderEdges();
      openDrawer('edge');
      return;
    }
    const card=event.target.closest('[data-graph-node]');
    if(!card){if(!event.target.closest('button'))clearSelection();return;}
    const key=card.dataset.graphNode;
    if(event.target.closest('[data-open-graph]')){enterGraph(key);return;}
    if(event.target.closest('[data-edit-task]')){openDrawer('task',key);return;}
    if(event.target.closest('[data-inspect-card]')){inspectCard(key);return;}
    if(event.shiftKey||event.ctrlKey||event.metaKey){select(key,true,true);return;}
    const port=event.target.closest('[data-port]');
    if(port?.dataset.port==='out'){
      select(key,true);
      linkFrom=linkFrom===key?null:key;
      renderCanvas();
    }else if(linkFrom&&linkFrom!==key)connect(linkFrom,key);
    else{
      select(key,true);
      if(port)message('Choose a prerequisite task, click its right-hand port, then this input.');
    }
  });
  canvas.addEventListener('dblclick',event=>{
    if(event.target.closest('[data-open-graph],[data-edit-task],[data-inspect-card],[data-port]'))return;
    const card=event.target.closest('[data-graph-node]');
    if(!card)return;
    const key=card.dataset.graphNode;
    if(isGraph(getTask(key)))enterGraph(key);
    else openDrawer('task',key);
  });
  function worldPoint(event){
    const rect=canvas.getBoundingClientRect(),v=model.viewport;
    return {x:(event.clientX-rect.left-v.x)/v.zoom,y:(event.clientY-rect.top-v.y)/v.zoom};
  }
  const limitPosition=value=>Math.max(-100000,Math.min(100000,value));
  canvas.addEventListener('pointerdown',event=>{
    if(event.button!==0||gesture)return;
    ignoreClick=false;
    const card=event.target.closest('[data-graph-node]'),port=event.target.closest('[data-port]');
    const start={pointer:event.pointerId,startX:event.clientX,startY:event.clientY,moved:false};
    if(port?.dataset.port==='out'){
      const point=worldPoint(event);
      gesture={...start,kind:'link',from:card.dataset.graphNode,worldX:point.x,worldY:point.y};
      return;
    }
    if(port||event.target.closest('[data-open-graph],[data-edit-task],[data-inspect-card],[data-graph-edge]')||linkFrom)return;
    if(card&&(event.shiftKey||event.ctrlKey||event.metaKey))return;
    if(!card&&event.target.closest('button'))return;
    const view=model.viewport;
    gesture=card?{...start,kind:'node',id:card.dataset.graphNode,positions:[]}:{...start,kind:'pan',x:view.x,y:view.y};
    // Capturing here would retarget a normal click to the canvas, including
    // clicks on card controls. Capture only after the gesture becomes a drag.
  });
  window.addEventListener('pointermove',event=>{
    if(!gesture||gesture.pointer!==event.pointerId)return;
    const drag=gesture,dx=event.clientX-drag.startX,dy=event.clientY-drag.startY;
    if(!drag.moved){
      if(Math.abs(dx)+Math.abs(dy)<=4)return;
      drag.moved=true;
      if(drag.kind==='node'){
        if(selection.has(drag.id))focusNode(drag.id);
        else select(drag.id,true);
        drag.positions=model.nodes.filter(node=>selection.has(node.id)).map(({id,x,y})=>({id,x,y}));
      }
      try{canvas.setPointerCapture?.(event.pointerId);}catch(_){/* Window handlers still receive the drag. */}
    }
    if(drag.kind==='link'){
      const point=worldPoint(event);
      drag.worldX=point.x;
      drag.worldY=point.y;
      renderEdges();
    }else if(drag.kind==='node'){
      for(const original of drag.positions){
        const node=getTask(original.id);
        if(!node)continue;
        node.x=Math.round(limitPosition(original.x+dx/model.viewport.zoom));
        node.y=Math.round(limitPosition(original.y+dy/model.viewport.zoom));
        const element=canvas.querySelector(`[data-graph-node="${node.id}"]`);
        if(element){element.style.left=node.x+'px';element.style.top=node.y+'px';}
      }
      renderEdges();
    }else{
      model.viewport.x=limitPosition(drag.x+dx);
      model.viewport.y=limitPosition(drag.y+dy);
      camera();
    }
  });
  function discardGesture(){
    const drag=gesture;
    gesture=null;
    if(drag?.moved)try{canvas.releasePointerCapture?.(drag.pointer);}catch(_){/* Pointer already released. */}
  }
  function endGesture(event,cancelled=false){
    if(!gesture||gesture.pointer!==event.pointerId)return;
    const drag=gesture;
    discardGesture();
    if(!drag.moved)return;
    ignoreClick=!cancelled;
    if(drag.kind==='link'){
      if(!cancelled){
        const target=document.elementFromPoint?.(event.clientX,event.clientY)?.closest('[data-graph-node]');
        if(target&&target.dataset.graphNode!==drag.from)connect(drag.from,target.dataset.graphNode);
        else message('Drop on a different task to create a dependency.');
      }
      renderEdges();
      return;
    }
    if(cancelled){
      if(drag.kind==='node'){
        for(const original of drag.positions){const node=getTask(original.id);if(node)Object.assign(node,original);}
      }else{
        model.viewport.x=drag.x;
        model.viewport.y=drag.y;
      }
    }else{
      if(drag.kind==='node'){
        const old=clone(documentRoot),level=levelAt(old,trail);
        for(const original of drag.positions){const node=level.nodes.find(n=>n.id===original.id);if(node)Object.assign(node,original);}
        history.push(old);
      }
      changed();
    }
    renderCanvas();
  }
  window.addEventListener('pointerup',endGesture);
  window.addEventListener('pointercancel',event=>endGesture(event,true));
  function panBy(x,y){
    model.viewport.x=limitPosition(model.viewport.x+x);
    model.viewport.y=limitPosition(model.viewport.y+y);
    changed();
    camera();
  }
  canvas.addEventListener('wheel',event=>{
    event.preventDefault();
    if(event.ctrlKey||event.metaKey){
      const rect=canvas.getBoundingClientRect();
      zoomTo(model.viewport.zoom*Math.exp(-event.deltaY*.004),event.clientX-rect.left,event.clientY-rect.top);
    }else panBy(-event.deltaX,-event.deltaY);
  },{passive:false});
  const directions={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
  canvas.addEventListener('keydown',event=>{
    if(globalThis.PySASKeys?.active||event.altKey)return;
    const {key,target}=event;
    if(key==='ContextMenu'||key==='F10'&&event.shiftKey){openContext(event,true);return;}
    if(key==='Escape'){event.preventDefault();clearSelection();return;}
    const modified=event.ctrlKey||event.metaKey;
    if(modified&&key.toLowerCase()==='a'){event.preventDefault();$('graph-select-all').click();return;}
    const focused=target.closest('[data-graph-node]')?.dataset.graphNode||focusedNode;
    const isSpace=key===' '||key==='Spacebar';
    if((key==='Enter'||isSpace)&&target.closest('button')&&!target.hasAttribute('data-graph-focus'))return;
    if(key==='Enter'){
      event.preventDefault();
      if(target.closest('[data-graph-edge]')){
        selectedEdge=model.edges[Number(target.dataset.graphEdge)];
        selection.clear();selected=null;linkFrom=null;
        drawSelection();renderEdges();openDrawer('edge');
      }else if(linkFrom&&focused&&linkFrom!==focused)connect(linkFrom,focused);
      else if(focused&&isGraph(getTask(focused)))enterGraph(focused);
      else if(focused)openDrawer('task',focused);
      else focusCanvas();
      return;
    }
    if(isSpace){
      event.preventDefault();
      const id=focused||model.nodes[0]?.id;
      if(id&&!event.repeat)select(id,true,true);
      return;
    }
    if(key==='Delete'){
      event.preventDefault();
      if(selectedEdge)$('graph-remove-edge').click();
      else deleteTask(true);
      return;
    }
    if(!Object.hasOwn(directions,key))return;
    event.preventDefault();
    if(!modified){
      const neighbor=nearest(model.nodes,focused,key);
      if(neighbor)focusNode(neighbor);
      return;
    }
    const targets=model.nodes.filter(node=>selection.size?selection.has(node.id):node.id===focused);
    if(!targets.length)return;
    const distance=event.shiftKey?50:10,[dx,dy]=directions[key];
    change(()=>{
      for(const node of targets){
        node.x=limitPosition(node.x+dx*distance);
        node.y=limitPosition(node.y+dy*distance);
      }
    },'move-'+targets.map(node=>node.id).join('-'));
  });
  function useGraphClipboard(event){
    return activePage&&!event.defaultPrevented&&!globalThis.PySASKeys?.active&&
      $('details-dialog').hidden&&!document.querySelector('dialog[open]')&&
      !event.target.closest?.('input,textarea,select,[contenteditable]:not([contenteditable="false"])');
  }
  document.addEventListener('copy',event=>{
    if(!useGraphClipboard(event)||!event.clipboardData||document.getSelection()?.isCollapsed===false)return;
    const ids=copySelection(),text=copyCards(model,ids);
    if(!text)return;
    event.clipboardData.setData('text/plain',text);
    event.preventDefault();
    copyMessage(ids.length);
  });
  document.addEventListener('paste',event=>{
    if(!useGraphClipboard(event))return;
    try{
      const fragment=readCards(event.clipboardData?.getData('text/plain'));
      if(!fragment)return;
      event.preventDefault();
      pasteCards(fragment,model,pastePoint());
    }catch(e){event.preventDefault();message(e.message,true);}
  });
  document.addEventListener('keydown',event=>{
    if(event.defaultPrevented||!activePage||globalThis.PySASKeys?.active||!$('details-dialog').hidden||document.querySelector('dialog[open]'))return;
    const editing=event.target.matches('input,textarea,select,[contenteditable="true"]');
    const {key}=event;
    if(!editing&&event.altKey&&!event.ctrlKey&&!event.metaKey){
      if(key==='Backspace'&&trail.length){event.preventDefault();$('graph-parent').click();}
      else if(Object.hasOwn(directions,key)){
        const [dx,dy]=directions[key],distance=event.shiftKey?192:80;
        event.preventDefault();
        panBy(-dx*distance,-dy*distance);
      }
      return;
    }
    if((event.ctrlKey||event.metaKey)&&key.toLowerCase()==='s'){event.preventDefault();saveGraph();return;}
    if(!editing&&(event.ctrlKey||event.metaKey)&&key.toLowerCase()==='z'){
      event.preventDefault();
      $(event.shiftKey?'graph-redo':'graph-undo').click();
    }
    if(key==='Escape'&&!editing){event.preventDefault();clearSelection();}
  });
  window.addEventListener('beforeunload',event=>{if(dirty){event.preventDefault();event.returnValue='';}});
  window.addEventListener('resize',()=>{closeMenus();});
  if(typeof ResizeObserver!=='undefined')new ResizeObserver(entries=>{$('graph-setup-strip').style.top=(entries[0].contentRect.height+36)+'px';positionMenus();}).observe($('page-graph').querySelector('.taskgraph-topbar'));
})();
