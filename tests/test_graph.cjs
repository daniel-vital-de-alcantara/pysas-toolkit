const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const h=require('../ui/graph.js');
const root=path.join(__dirname,'..');
const clone=value=>JSON.parse(JSON.stringify(value));
const pause=ms=>new Promise(done=>setTimeout(done,ms));
async function settle(check){for(let i=0;i<180;i++){await pause(5);if(check())return;}assert.fail('Graph did not settle');}
const node=(id,x=0,y=0)=>({...h.task(id,x,y),id});
function graph(nodes=[],edges=[],setup=[]){return {...h.empty(),id:'example',nodes,edges,setup};}

test('task graph permits incomplete drafts but rejects cycles, duplicate and setup links',()=>{
  const g=graph([node('A'),node('B')],[],[node('S')]);assert.equal(h.validate(g).nodes.length,2);assert.equal(h.validate(graph()).nodes.length,0);
  const linked=h.link(g,'A','B');assert.deepEqual(h.order(linked),['A','B']);assert.equal(g.edges.length,0);
  for(const [from,to] of [['B','A'],['A','B'],['A','A'],['S','A'],['Missing','B']])assert.throws(()=>h.link(linked,from,to));
});
test('remove, duplicate and layout preserve source definitions and unrelated dependencies',()=>{
  const g=graph(['A','B','C','D'].map(key=>node(key)),[{from:'A',to:'B'},{from:'B',to:'C'},{from:'A',to:'D'}],[node('S')]);
  g.nodes[1].rows[0].source_kind='inline';g.nodes[1].rows[0].code='%let ids=12;';const copy=h.duplicate(g,'B');assert.equal(copy.nodes.length,5);assert.equal(copy.nodes[4].rows[0].code,'%let ids=12;');assert.notEqual(copy.nodes[4].rows[0].id,g.nodes[1].rows[0].id);assert.equal(copy.edges.length,3);
  const removed=h.remove(g,'B');assert.deepEqual(removed.edges,[{from:'A',to:'D'}]);const layout=h.arrange(g),map=Object.fromEntries(layout.nodes.map(n=>[n.id,n]));assert.ok(map.A.x<map.B.x&&map.B.x<map.C.x);assert.notEqual(map.B.y,map.D.y);assert.equal(g.nodes[0].x,0);
});
test('camera fit, directional navigation and history retain layout and sources',()=>{
  const g=graph([node('A',100,100),node('B',500,100),node('C',100,400)]);assert.equal(h.nearest(g.nodes,'A','ArrowRight'),'B');assert.equal(h.nearest(g.nodes,'A','ArrowDown'),'C');assert.equal(h.nearest(g.nodes,'A','ArrowLeft'),'A');
  const fit=h.fitView(g.nodes,900,450);assert.ok(fit.zoom>=.25&&fit.zoom<=1.2);const history=new h.History();history.push(g);const after=h.duplicate(g,'A');assert.equal(history.undo(after).nodes.length,3);assert.equal(history.redo(g).nodes.length,4);assert.equal(g.nodes.length,3);
});

function harness(t,{automatic=true}={}){
  const dom=new JSDOM(fs.readFileSync(path.join(root,'ui/index.html'),'utf8'),{url:'http://localhost/#graph',runScripts:'outside-only',pretendToBeVisual:true});t.after(()=>dom.window.close());
  const w=dom.window,$=id=>w.document.getElementById(id),requests=[],uploads=[],saves=[],sourceInfo=new Map(),snapshot={token:'csrf',windows:false,files:['connection.egp'],commands:[],shared_work:{enabled:false,path:'/server/shared',libref:'VDI'}};
  let imported=null,jobs=null,xhrHandler=null,failure='',deferred=new Map();
  const ref=name=>({path:'tasks/stream-sources/'+name,name,sha256:'a'.repeat(64),lines:20,has_code:true,sections:['Extract','Summary'],...sourceInfo.get(name)});
  const catalog={programs:[{id:'A',name:'Libraries',flow:'Setup',member:'A/code.sas'},{id:'B',name:'Extract',flow:'Tasks',member:'B/code.sas'},{id:'External',name:'Linked source',flow:'Tasks',member:null}],warnings:[]};
  const ready=result=>({id:'job',status:'READY',result});
  w.confirm=()=>true;
  w.XMLHttpRequest=class{constructor(){this.upload={};this.status=200;}open(method,url){this.url=url;}setRequestHeader(key,value){assert.equal(key,'X-PySAS-Token');assert.equal(value,'csrf');}send(file){uploads.push({url:this.url,file});setImmediate(()=>{const finish=result=>{this.responseText=JSON.stringify(result);this.onload();};this.upload.onprogress?.({lengthComputable:true,loaded:1,total:1});if(xhrHandler)return xhrHandler(this.url,file,finish);finish(this.url==='/api/task-graph-import'?{graph:clone(imported)}:ref(file.name));});}};
  const host={request:async(url,data)=>{requests.push({url,data:data?clone(data):null});if(deferred.has(url)){const fn=deferred.get(url);deferred.delete(url);return fn(data);}if(failure)throw Error(failure);
      if(url==='/api/task-graph-source'){
        const name=data.path.split(/[\\/]/).at(-1);
        return {...ref(name),path:data.path,name:data.name||name,...(/^(?:[a-z]:[\\/]|[\\/])/i.test(data.path)?{origin_path:data.path}:{})};
      }
      if(url==='/api/task-graph-refresh')return {graph:data.graph};
      if(url==='/api/submit')return {id:'graph-run-1'};
      if(url==='/api/stop')return {ok:true};
      if(url==='/api/graph-auto-click')return data.ticket?{clicked:true}:{ticket:'hover'};
      if(url==='/api/task-graph-file')return data.graph;
      if(url==='/api/task-graph-history')return {cards:[]};
      if(url==='/api/task-graph-browse')return {file:{...ref('linked'+data.suffix),origin_path:'C:/code/linked'+data.suffix}};
      if(url==='/api/task-graph-check')return {nodes:data.graph.nodes.length,setup:data.graph.setup.length,edges:data.graph.edges.length};
      if(url==='/api/stream-job'){const custom=jobs?.(data);if(custom)return custom;if(data.kind==='connection')return ready({egp:automatic||data.path?ref(data.path?.split('/').at(-1)||'connection.egp'):null,catalog});if(data.kind==='project')return ready({project:data.project,catalog});return ready({file:ref(data.program_id+'.sas'),program:catalog.programs.find(p=>p.id===data.program_id)});}
      if(url==='/api/stream-analyze')return {lines:data.code.split('\n').length,has_code:!!data.code.trim(),sections:[...data.code.matchAll(/section_start: (.+?);/g)].map(match=>match[1]),section_issues:[]};
      throw Error('Unexpected endpoint: '+url);
    },startRun:async(data,options)=>{requests.push({url:options.endpoint||'/api/submit',data:clone(data),options});if(options.overview!==false)host.navigate('overview');return {id:'graph-run-1'};},
    inspect:async id=>requests.push({url:'/inspect',id}),inspectPath:path=>requests.push({url:'/inspect-path',path}),
    saveGraphFile:async(graph,{current})=>{const value=await host.request('/api/task-graph-file',{graph});if(!current())return null;saves.push(clone(value));return {name:graph.name+'.graph.json',download:false};},
    navigate:page=>{w.document.body.classList.toggle('graph-page',page==='graph');$('page-overview').hidden=page!=='overview';$('page-graph').hidden=page!=='graph';},badge:(status,label)=>label||status,timer:task=>task.elapsed==null?'':task.elapsed+'s',refresh:async()=>{},expectedText:()=>''};
  w.PySASGraphHost=host;
  for(const filename of ['stream.js','source-cards.js','graph-layout.js','graph.js'])w.eval(fs.readFileSync(path.join(root,'ui',filename),'utf8'));
  $('page-overview').hidden=true;$('page-graph').hidden=false;w.document.body.classList.add('graph-page');w.PySASGraph.update(snapshot,'graph');
  $('graph-canvas').getBoundingClientRect=()=>({left:0,top:0,width:1100,height:800});$('graph-canvas').setPointerCapture=()=>{};$('graph-canvas').releasePointerCapture=()=>{};
  const input=(element,value)=>{if(typeof element==='string')element=$(element);element.value=value;element.dispatchEvent(new w.Event('input',{bubbles:true}));};
  const change=(element,value)=>{if(typeof element==='string')element=$(element);element.value=value;element.dispatchEvent(new w.Event('change',{bubbles:true}));};
  const nodes=()=>[...$('graph-nodes').children],rows=()=>[...$('graph-task-sources').querySelectorAll('[data-source-row]')];
  const upload=async(element,name)=>{Object.defineProperty(element,'files',{configurable:true,value:[new w.File(['test'],name)]});element.dispatchEvent(new w.Event('change',{bubbles:true}));await pause(15);};
  const start=()=>settle(()=>requests.some(r=>r.url==='/api/stream-job')&&$('graph-connection-summary').textContent!=='Reading project…');
  const add=name=>{$('graph-add-task').click();if(name)input('graph-task-name',name);return nodes().at(-1).dataset.graphNode;};
  const inline=async(code='%let ids=12;')=>{change(rows()[0].querySelector('[data-source-field="source_kind"]'),'inline');input(rows()[0].querySelector('textarea'),code);await settle(()=>!$('graph-save').disabled);};
  const save=async()=>{const prior=saves.length;$('graph-save').click();await settle(()=>saves.length>prior&&!$('graph-save').disabled);return saves.at(-1);};
  const key=(element,key,extras={})=>element.dispatchEvent(new w.KeyboardEvent('keydown',{bubbles:true,cancelable:true,key,...extras}));
  const pointer=(type,target,x,y,extras={})=>{const event=new w.Event(type,{bubbles:true,cancelable:true});Object.defineProperties(event,Object.fromEntries(Object.entries({pointerId:1,button:0,clientX:x,clientY:y,...extras}).map(([name,value])=>[name,{value}])));target.dispatchEvent(event);};
  return {w,$,snapshot,ref,catalog,ready,requests,uploads,saves,start,add,inline,save,rows,nodes,input,change,upload,key,pointer,sourceInfo,setImported:value=>imported=value,setJobs:value=>jobs=value,setXHR:value=>xhrHandler=value,setFailure:value=>failure=value,setDefer:(url,fn)=>deferred.set(url,fn)};
}

test('canvas preserves editing on non-Windows and never starts a run automatically',async t=>{
  const {$,requests,start,add,rows,nodes}=harness(t);await start();assert.equal($('graph-empty').hidden,false);assert.equal($('graph-run').disabled,true);add('Extract cases');assert.equal(nodes().length,1);assert.equal(rows().length,1);assert.equal($('graph-drawer').hidden,false);assert.equal($('graph-task-context').textContent.includes('one task'),true);assert.equal(requests.some(r=>r.url.includes('-run')),false);assert.ok(nodes()[0].querySelector('[data-port="out"]'));assert.equal($('graph-empty').hidden,true);
});
test('task definitions mix inline code, files and selected sections and survive save',async t=>{
  const {w,$,start,add,inline,rows,upload,change,save}=harness(t);await start();add('Cases');await inline('%let ids=12,24;');$('graph-task-sources').querySelector('.source-add').click();await upload(rows()[1].querySelector('[data-source-file]'),'extract.sas');await settle(()=>!$('graph-save').disabled);change(rows()[1].querySelector('[data-unit-field="mode"]'),'section');
  for(const name of ['Summary','Extract']){const box=rows()[1].querySelector(`[data-unit-section="${name}"]`);box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));}
  const saved=await save();assert.equal(saved.nodes[0].rows[0].code,'%let ids=12,24;');assert.deepEqual(saved.nodes[0].rows[1].sections,['Extract','Summary']);assert.equal('analysis' in saved.nodes[0].rows[0],false);assert.equal('sections' in saved.nodes[0].rows[1].file,false);
});
test('named sections and ranges show incomplete status and instructions without disabling graph drafts',async t=>{
  const {$,start,add,rows,upload,change,sourceInfo,save,nodes}=harness(t);await start();add();sourceInfo.set('plain.sas',{sections:[]});await upload(rows()[0].querySelector('[data-source-file]'),'plain.sas');change(rows()[0].querySelector('[data-unit-field="mode"]'),'section');assert.match(rows()[0].textContent,/No complete named sections/);assert.match(rows()[0].textContent,/section_start: My section/);assert.match(nodes()[0].textContent,/Needs definition/);change(rows()[0].querySelector('[data-unit-field="mode"]'),'lines');assert.match(rows()[0].querySelector('.source-status').textContent,/first or last line/);assert.equal((await save()).nodes[0].rows[0].mode,'lines');
});
test('click linking, cycle rejection and dependency removal work on real canvas controls',async t=>{
  const {$,start,add,nodes,save}=harness(t);await start();const a=add('A'),b=add('B');$('graph-close-drawer').click();nodes()[0].querySelector('[data-graph-focus]').click();$('graph-connect').click();nodes()[1].querySelector('[data-graph-focus]').click();assert.deepEqual((await save()).edges,[{from:a,to:b}]);nodes()[1].querySelector('[data-port="out"]').click();nodes()[0].querySelector('[data-port="in"]').click();assert.match($('graph-status').textContent,/Circular/);assert.equal((await save()).edges.length,1);$('graph-edges').querySelector('[data-graph-edge]').dispatchEvent(new ($('graph-canvas').ownerDocument.defaultView.MouseEvent)('click',{bubbles:true}));$('graph-remove-edge').click();assert.equal((await save()).edges.length,0);
});
test('pointer dragging moves nodes in canvas coordinates and port dragging creates a dependency',async t=>{
  const {w,$,start,add,nodes,save,pointer}=harness(t);await start();const a=add('A'),b=add('B');$('graph-close-drawer').click();let before=await save(),n=before.nodes[0];pointer('pointerdown',nodes()[0].querySelector('[data-graph-focus]'),100,100);pointer('pointermove',$('graph-canvas'),180,145);pointer('pointerup',$('graph-canvas'),180,145);$('graph-canvas').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));let moved=await save();assert.equal(moved.nodes[0].x,n.x+80);assert.equal(moved.nodes[0].y,n.y+45);
  pointer('pointerdown',nodes()[0].querySelector('[data-port="out"]'),100,100);pointer('pointermove',$('graph-canvas'),350,200);w.document.elementFromPoint=()=>nodes()[1].querySelector('[data-port="in"]');pointer('pointerup',$('graph-canvas'),350,200);$('graph-canvas').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));assert.deepEqual((await save()).edges,[{from:a,to:b}]);
});
test('keyboard browsing, linking, moving and undo retain the dependency plan',async t=>{
  const {$,start,add,nodes,save,key}=harness(t);await start();const a=add('A'),b=add('B');$('graph-close-drawer').click();$('graph-arrange').click();nodes()[0].querySelector('[data-graph-focus]').click();$('graph-connect').click();key($('graph-canvas'),'ArrowDown');key($('graph-canvas'),'Enter');let saved=await save();assert.deepEqual(saved.edges,[{from:a,to:b}]);const oldX=saved.nodes[1].x;key($('graph-canvas'),'ArrowRight',{ctrlKey:true});assert.equal((await save()).nodes[1].x,oldX+10);$('graph-undo').click();saved=await save();assert.equal(saved.nodes[1].x,oldX);assert.equal(saved.edges.length,1);$('graph-redo').click();assert.equal((await save()).nodes[1].x,oldX+10);
});
test('shared setup cards reorder separately and do not acquire dependency arrows',async t=>{
  const {$,start,input,inline,save,w}=harness(t);await start();for(const name of ['Libraries','Parameters']){$('graph-add-setup').click();input('graph-task-name',name);await inline('%let '+name+'=1;');}assert.equal($('graph-dependencies').hidden,true);$('graph-setup-earlier').click();assert.deepEqual((await save()).setup.map(n=>n.name),['Parameters','Libraries']);
  const items=()=>[...$('graph-setup-list').querySelectorAll('[data-graph-setup]')];function drag(type,target,x){const event=new w.Event(type,{bubbles:true,cancelable:true});Object.defineProperties(event,{clientX:{value:x},dataTransfer:{value:{setData(){}}}});target.dispatchEvent(event);}items()[1].getBoundingClientRect=()=>({left:0,width:100});drag('dragstart',items()[0],0);drag('dragover',items()[1],90);drag('drop',items()[1],90);const saved=await save();assert.deepEqual(saved.setup.map(n=>n.name),['Libraries','Parameters']);assert.deepEqual(saved.edges,[]);
});
test('EGP task sources use process flows, ordered selections and the same background reader',async t=>{
  const {w,start,add,rows,change,save}=harness(t);await start();add();change(rows()[0].querySelector('[data-source-field="source_kind"]'),'egp');await settle(()=>rows()[0].querySelector('[data-egp-program="A"]'));assert.equal(rows()[0].querySelector('[data-egp-program="External"]').disabled,true);
  for(const key of ['B','A']){const box=rows()[0].querySelector(`[data-egp-program="${key}"]`);box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));await settle(()=>!rows()[0].querySelector('[aria-busy="true"]')&&rows()[0].querySelectorAll('.source-program [data-unit-field="mode"]').length===(key==='B'?1:2));}
  assert.deepEqual((await save()).nodes[0].rows[0].programs.map(p=>p.program_id),['B','A']);rows()[0].querySelectorAll('.source-program')[1].querySelector('[data-source-action="program-up"]').click();assert.deepEqual((await save()).nodes[0].rows[0].programs.map(p=>p.program_id),['A','B']);
});
test('background extraction survives selecting another task and cannot resurrect a deleted task',async t=>{
  const {w,$,start,add,rows,change,nodes,setJobs,ready,ref,save}=harness(t);let finish;await start();setJobs(data=>data.kind==='program'?new Promise(resolve=>{finish=()=>resolve(ready({file:ref('extracted.sas')}));}):null);const first=add('First');change(rows()[0].querySelector('[data-source-field="source_kind"]'),'egp');await settle(()=>rows()[0].querySelector('[data-egp-program="A"]'));let box=rows()[0].querySelector('[data-egp-program="A"]');box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));await settle(()=>finish);add('Second');assert.equal(nodes().length,2);finish();await settle(()=>!$('graph-save').disabled);assert.equal((await save()).nodes.find(n=>n.id===first).rows[0].programs[0].file.name,'extracted.sas');
  nodes()[0].querySelector('[data-edit-task]').click();rows()[0].querySelector('[data-source-action="program-remove"]').click();box=rows()[0].querySelector('[data-egp-program="A"]');box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));await pause(10);$('graph-remove-node').click();finish();await pause(20);assert.equal((await save()).nodes.length,1);
});
test('portable import restores viewport, source choices, setup and links; export offers file Copy',async t=>{
  const {$,start,upload,setImported,ref,save,requests}=harness(t);await start();const g=graph([node('A',-80,95),node('B',400,130)],[{from:'A',to:'B'}],[node('Setup')]);g.viewport={x:-120,y:210,zoom:.75};g.egp=ref('connection.egp');g.nodes[0].rows[0].file=ref('source.sas');g.nodes[0].rows[0].mode='lines';g.nodes[0].rows[0].row_end=7;g.nodes[1].export_tables=true;setImported(g);await upload($('graph-import'),'graph.json');await settle(()=>$('graph-nodes').children.length===2);const saved=await save();assert.deepEqual(saved.viewport,g.viewport);assert.deepEqual(saved.edges,g.edges);assert.equal(saved.nodes[0].rows[0].row_end,7);assert.equal(saved.nodes[1].export_tables,true);assert.equal(requests.filter(r=>r.url==='/api/task-graph-file').length,1);assert.equal(requests.some(r=>r.url.startsWith('/api/task-graphs')),false);
});
test('panning and zooming preserve the world point and are remembered in JSON',async t=>{
  const {w,$,start,add,save,pointer}=harness(t);await start();add();$('graph-close-drawer').click();const initial=(await save()).viewport;pointer('pointerdown',$('graph-canvas'),500,350);pointer('pointermove',$('graph-canvas'),540,390);pointer('pointerup',$('graph-canvas'),540,390);$('graph-canvas').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));let current=await save();assert.equal(current.viewport.x,initial.x+40);assert.equal(current.viewport.y,initial.y+40);const before=current.viewport;const wheel=new w.WheelEvent('wheel',{bubbles:true,cancelable:true,ctrlKey:true,deltaY:-50,clientX:400,clientY:300});$('graph-canvas').dispatchEvent(wheel);current=await save();assert.ok(current.viewport.zoom>before.zoom);assert.ok(Math.abs((400-before.x)/before.zoom-(400-current.viewport.x)/current.viewport.zoom)<.0001);
});
test('task duplication and deletion keep unrelated source cards and links',async t=>{
  const {$,start,add,inline,save,nodes}=harness(t);await start();const key=add('Original');await inline();$('graph-duplicate-task').click();let saved=await save();assert.equal(saved.nodes.length,2);assert.equal(saved.nodes[1].rows[0].code,'%let ids=12;');assert.notEqual(saved.nodes[0].rows[0].id,saved.nodes[1].rows[0].id);$('graph-remove-node').click();saved=await save();assert.equal(saved.nodes.length,1);assert.equal(saved.nodes[0].id,key);
});
test('selecting a different canvas task switches the editing drawer to that task',async t=>{
  const {$,start,add,inline,nodes,input,rows,save}=harness(t);await start();const first=add('First');await inline('%let first=1;');const second=add('Second');await inline('%let second=2;');
  nodes()[0].querySelector('[data-graph-focus]').click();assert.equal($('graph-task-name').value,'First');assert.equal(rows()[0].querySelector('textarea').value,'%let first=1;');
  input('graph-task-name','First updated');input(rows()[0].querySelector('textarea'),'%let first=3;');await settle(()=>!$('graph-save').disabled);
  const saved=await save();assert.equal(saved.nodes.find(n=>n.id===first).name,'First updated');assert.equal(saved.nodes.find(n=>n.id===first).rows[0].code,'%let first=3;');assert.equal(saved.nodes.find(n=>n.id===second).rows[0].code,'%let second=2;');
});
test('pending restore protects edits made during upload and source errors stay local',async t=>{
  const {$,start,add,input,upload,setXHR,save,setFailure}=harness(t);await start();add('Current');let finish;setXHR((url,file,done)=>{finish=()=>done({graph:graph([node('Imported')])});});await upload($('graph-import'),'graph.json');input('graph-task-name','Latest name');finish();await settle(()=>$('graph-use-import').hidden===false);assert.equal((await save()).nodes[0].name,'Latest name');$('graph-use-import').click();assert.equal((await save()).nodes[0].name,'Imported');setFailure('Cannot save this folder');$('graph-save').click();await settle(()=>$('graph-file-status').textContent.includes('Cannot save'));assert.equal($('error').textContent,'');
});
test('late save cannot attach an old plan to a new graph',async t=>{
  const {$,start,add,setDefer,saves}=harness(t);await start();add('Old task');let finish;
  setDefer('/api/task-graph-file',data=>new Promise(resolve=>{finish=()=>resolve(data.graph);}));$('graph-save').click();await settle(()=>finish);
  $('graph-new').click();await settle(()=>$('graph-save').disabled===false);assert.equal($('graph-nodes').children.length,0);finish();await pause(20);assert.equal(saves.length,0);assert.equal($('graph-file-status').textContent,'');
});
test('untrusted names are escaped and polling never takes the inline editor focus',async t=>{
  const {w,$,start,add,inline,nodes,rows,input,snapshot}=harness(t);await start();add('<img src=x onerror=alert(1)>');await inline();assert.equal(nodes()[0].querySelector('img'),null);assert.match(nodes()[0].textContent,/<img/);const editor=rows()[0].querySelector('textarea');editor.focus();editor.setSelectionRange(3,5);w.PySASGraph.update(snapshot,'graph');assert.equal(w.document.activeElement,editor);assert.equal(editor.selectionStart,3);input(editor,'%let ids=13;');await settle(()=>!$('graph-save').disabled);assert.equal(w.document.activeElement.tagName,'TEXTAREA');assert.equal(w.document.activeElement.value,'%let ids=13;');
});

test('Auto Arrange moves intermediate cards away from curves; manual placement never reroutes a link',()=>{
  const triangle=graph(['A','B','C'].map(key=>node(key)),[{from:'A',to:'C'},{from:'A',to:'B'},{from:'B',to:'C'}]);
  const arranged=h.arrange(triangle),byId=Object.fromEntries(arranged.nodes.map(n=>[n.id,n])),geometry=require('../ui/graph-layout.js');
  assert.ok(byId.A.x<byId.B.x&&byId.B.x<byId.C.x);const link=geometry.route(byId.A,byId.C,arranged.nodes);
  const b={left:byId.B.x-12,right:byId.B.x+h.WIDTH+12,top:byId.B.y-12,bottom:byId.B.y+h.HEIGHT+12};
  assert.ok(link.points.slice(1).every((p,i)=>!geometry.intersects(link.points[i],p,b)));
  const straight=[node('A',0,0),node('B',374,0),node('C',748,0)],routed=geometry.route(straight[0],straight[2],straight);
  assert.equal(routed.routed,false);assert.match(routed.path,/ C/);assert.doesNotMatch(routed.path,/Q/);const obstacle={left:362,right:650,top:-12,bottom:170};assert.ok(routed.points.slice(1).some((p,i)=>geometry.intersects(routed.points[i],p,obstacle)));
  straight[1].y=700;assert.equal(geometry.route(straight[0],straight[2],straight).path,routed.path);
  const large=h.arrange(graph(Array.from({length:200},(_,i)=>node('N'+i)),Array.from({length:199},(_,i)=>({from:'N'+i,to:'N'+(i+1)}))));assert.equal(h.validate(large).nodes.length,200);
});

test('Auto Arrange clears cards from multiple spanning curves without changing code or dependencies',()=>{
  const pairs=[['A','B'],['A','C'],['B','D'],['C','E'],['D','F'],['E','F'],['A','F'],['B','F'],['C','F']];
  const original=graph('ABCDEF'.split('').map(key=>node(key)),pairs.map(([from,to])=>({from,to}))),arranged=h.arrange(original),geometry=require('../ui/graph-layout.js');
  for(const edge of arranged.edges){const curve=geometry.route(arranged.nodes.find(n=>n.id===edge.from),arranged.nodes.find(n=>n.id===edge.to));assert.equal(curve.routed,false);
    for(const n of arranged.nodes.filter(n=>![edge.from,edge.to].includes(n.id))){const box={left:n.x-12,right:n.x+h.WIDTH+12,top:n.y-12,bottom:n.y+h.HEIGHT+12};assert.ok(curve.points.slice(1).every((p,i)=>!geometry.intersects(curve.points[i],p,box)),`${edge.from}→${edge.to} crosses ${n.id}`);}
  }
  for(const a of arranged.nodes)for(const b of arranged.nodes)if(a!==b)assert.ok(Math.abs(a.x-b.x)>=h.WIDTH||Math.abs(a.y-b.y)>=h.HEIGHT);
  assert.deepEqual(arranged.edges,original.edges);assert.deepEqual(arranged.nodes.map(n=>n.rows),original.nodes.map(n=>n.rows));assert.deepEqual(h.arrange(original),arranged);
});

test('prerequisite and dependent selection traverses every level, includes the seeds and handles joins',()=>{
  const g=graph('ABCDEF'.split('').map(key=>node(key)),[['A','B'],['B','C'],['A','D'],['C','E'],['D','E']].map(([from,to])=>({from,to})));
  assert.deepEqual(h.related(g,['E']),'ABCDE'.split(''));
  assert.deepEqual(h.related(g,['E'],'upstream',false),['C','D','E']);
  assert.deepEqual(h.related(g,['B','F'],'downstream'),['B','C','E','F']);
  assert.deepEqual(h.related(g,['Missing']),[]);assert.deepEqual(h.related(g,[]),[]);
  g.edges.push({from:'E',to:'A'});assert.deepEqual(h.related(g,['E']),'ABCDE'.split(''));
});

test('alignment and distribution change selected positions without touching sources or edges',()=>{
  const g=graph([node('A',20,90),node('B',170,30),node('C',500,200),node('D',900,500)],[{from:'A',to:'C'}]);
  const left=h.align(g,['A','B','C'],'left');assert.deepEqual(left.nodes.slice(0,3).map(n=>n.x),[20,20,20]);assert.equal(left.nodes[3].x,900);assert.deepEqual(left.edges,g.edges);
  assert.equal(h.align(g,['A','B'],'right').nodes[0].x,170);assert.equal(h.align(g,['A','B'],'center').nodes[0].x,95);assert.equal(h.align(g,['A','B'],'top').nodes[0].y,30);assert.equal(h.align(g,['A','B'],'bottom').nodes[1].y,90);assert.equal(h.align(g,['A','B'],'middle').nodes[0].y,60);
  assert.deepEqual(h.align(g,['A','B','C'],'horizontal').nodes.slice(0,3).map(n=>n.x),[20,260,500]);assert.deepEqual(h.align(g,['A','B','C'],'vertical').nodes.slice(0,3).map(n=>n.y),[115,30,200]);assert.equal(g.nodes[1].x,170);
});

test('Shift selection supports repeated alignment, group dragging and one-step undo',async t=>{
  const {w,$,start,add,nodes,save,pointer}=harness(t);await start();add('A');add('B');add('C');$('graph-close-drawer').click();$('graph-arrange').click();
  nodes()[0].querySelector('[data-graph-focus]').click();nodes()[1].querySelector('[data-graph-focus]').dispatchEvent(new w.MouseEvent('click',{bubbles:true,shiftKey:true}));
  assert.equal($('graph-nodes').querySelectorAll('.selected').length,2);assert.match($('graph-selection-count').textContent,/2 selected/);
  $('graph-align-menu').querySelector('[data-graph-align="left"]').click();assert.equal($('graph-nodes').querySelectorAll('.selected').length,2);
  let before=await save();assert.equal(before.nodes[0].x,before.nodes[1].x);assert.equal($('graph-align-menu').querySelector('[data-graph-align="horizontal"]').disabled,true);
  pointer('pointerdown',nodes()[0].querySelector('[data-graph-focus]'),100,100);pointer('pointermove',$('graph-canvas'),150,130);pointer('pointerup',$('graph-canvas'),150,130);$('graph-canvas').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  let moved=await save();for(let i=0;i<2;i++){assert.equal(moved.nodes[i].x,Math.round(before.nodes[i].x+50/before.viewport.zoom));assert.equal(moved.nodes[i].y,Math.round(before.nodes[i].y+30/before.viewport.zoom));}assert.equal(moved.nodes[2].y,before.nodes[2].y);
  $('graph-undo').click();assert.deepEqual((await save()).nodes.map(n=>[n.x,n.y]),before.nodes.map(n=>[n.x,n.y]));
});

test('full graph run stays on the canvas with the graph definition and no inspector',async t=>{
  const {w,$,snapshot,start,add,inline,requests}=harness(t);await start();add('A');await inline();$('graph-close-drawer').click();snapshot.windows=true;w.PySASGraph.update(snapshot,'graph');assert.equal($('graph-run').disabled,false);assert.equal($('graph-run').hidden,false);
  $('graph-run').click();await settle(()=>requests.some(r=>r.url==='/api/submit'));const submitted=requests.find(r=>r.url==='/api/submit').data;assert.equal(submitted.action,'task-graph');assert.equal(submitted.graph.nodes.length,1);assert.equal(submitted.task_id,undefined);assert.equal($('page-overview').hidden,true);assert.equal($('page-graph').hidden,false);assert.equal(requests.some(r=>r.url==='/inspect'),false);
});

test('manual task can run while another card is incomplete, but full graph remains blocked',async t=>{
  const {w,$,snapshot,start,add,inline,nodes,requests}=harness(t);await start();const a=add('A');await inline();add('Incomplete B');nodes()[0].querySelector('[data-edit-task]').click();snapshot.windows=true;w.PySASGraph.update(snapshot,'graph');
  assert.equal($('graph-run').disabled,true);assert.equal($('graph-run-task').disabled,false);assert.match($('graph-run-task').parentElement.textContent,/Prerequisites are not submitted/);
  $('graph-run-task').click();await settle(()=>requests.some(r=>r.url==='/api/submit'));assert.equal(requests.find(r=>r.url==='/api/submit').data.task_id,a);
});

test('running node badges, global stop and latest inspector use the actual graph command',async t=>{
  const {w,$,snapshot,start,add,inline,save,nodes,requests}=harness(t);await start();const a=add('A');await inline();const model=await save();snapshot.windows=true;snapshot.commands=[{id:'running',action:'task-graph',graph_id:model.id,name:model.name,status:'RUNNING',started:1,tasks:{[a]:{key:a,name:'A',status:'RUNNING',started:1}}}];w.PySASGraph.update(snapshot,'graph');
  assert.equal($('graph-run').disabled,true);assert.equal($('graph-stop').hidden,false);assert.equal(nodes()[0].classList.contains('task-running'),true);$('graph-stop').click();await settle(()=>requests.some(r=>r.url==='/api/stop'));assert.equal(requests.find(r=>r.url==='/api/stop').data.id,'running');$('graph-inspect-run').click();assert.equal(requests.find(r=>r.url==='/inspect').id,'running');
});

test('restored file references without section metadata are scanned before they become ready',async t=>{
  const {$,start,upload,setImported,ref,rows,change,sourceInfo}=harness(t);await start();const g=graph([node('A')]);g.egp=ref('connection.egp');g.nodes[0].rows[0].file={path:'tasks/stream-sources/restored.sas',name:'restored.sas',sha256:'a'.repeat(64)};sourceInfo.set('restored.sas',{sections:['New section'],lines:4});setImported(g);
  await upload($('graph-import'),'graph.json');await settle(()=>$('graph-nodes').children.length===1);$('graph-nodes').querySelector('[data-edit-task]').click();await settle(()=>rows()[0].querySelector('.source-status').textContent.includes('Defined'));change(rows()[0].querySelector('[data-unit-field="mode"]'),'section');assert.ok(rows()[0].querySelector('[data-unit-section="New section"]'));assert.match(rows()[0].textContent,/Refresh source/);
});

test('file refresh revalidates selected sections and a late result cannot replace a newer upload',async t=>{
  const {$,start,add,upload,rows,change,sourceInfo,setDefer,ref,save}=harness(t);await start();add();await upload(rows()[0].querySelector('[data-source-file]'),'old.sas');await settle(()=>!$('graph-save').disabled);change(rows()[0].querySelector('[data-unit-field="mode"]'),'section');
  sourceInfo.set('old.sas',{sections:['Latest'],sha256:'b'.repeat(64)});rows()[0].querySelector('[data-source-action="refresh-source"]').click();await settle(()=>rows()[0].querySelector('[data-unit-section="Latest"]'));
  let finish;setDefer('/api/task-graph-source',()=>new Promise(resolve=>{finish=()=>resolve(ref('old.sas'));}));rows()[0].querySelector('[data-source-action="refresh-source"]').click();await settle(()=>finish);await upload(rows()[0].querySelector('[data-source-file]'),'new.sas');finish();await settle(()=>!$('graph-save').disabled);
  assert.equal((await save()).nodes[0].rows[0].file.name,'new.sas');assert.equal(rows()[0].querySelector('[data-unit-section="Latest"]'),null);
});

test('inline sections are detected after starting with an empty editor and use checked source order',async t=>{
  const {w,$,start,add,inline,rows,change,save}=harness(t);await start();add();await inline('* (please do not delete) section_start: First;\n%let ids=1;\n* (please do not delete) section_end: First;\n* (please do not delete) section_start: Second;\n%put &ids.;\n* (please do not delete) section_end: Second;');
  change(rows()[0].querySelector('[data-unit-field="mode"]'),'section');for(const name of ['Second','First']){const box=rows()[0].querySelector(`[data-unit-section="${name}"]`);assert.ok(box);box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));}
  assert.deepEqual((await save()).nodes[0].rows[0].sections,['First','Second']);
});

test('restored EGP program sections are selectable without a source_kind field on the program',async t=>{
  const {w,$,start,upload,setImported,ref,rows,change,save}=harness(t);await start();const g=graph([node('A')]);g.egp=ref('connection.egp');g.nodes[0].rows=[{...h.source(),id:'project',source_kind:'egp',project:ref('connection.egp'),programs:[{id:'program',program_id:'A',name:'Libraries',flow:'Setup',file:ref('embedded.sas'),mode:'whole',row_start:null,row_end:null,sections:[]}]}];setImported(g);
  await upload($('graph-import'),'graph.json');await settle(()=>$('graph-nodes').children.length===1);$('graph-nodes').querySelector('[data-edit-task]').click();await settle(()=>!$('graph-save').disabled);
  const program=rows()[0].querySelector('[data-source-unit="program"]');change(program.querySelector('[data-unit-field="mode"]'),'section');const box=rows()[0].querySelector('[data-source-unit="program"] [data-unit-section="Extract"]');assert.ok(box);box.checked=true;box.dispatchEvent(new w.Event('change',{bubbles:true}));assert.deepEqual((await save()).nodes[0].rows[0].programs[0].sections,['Extract']);
});

async function selectionFixture(t){
  const f=harness(t);await f.start();
  const value=graph('ABCDE'.split('').map((key,i)=>node(key,i*374,0)),[['A','B'],['B','C'],['A','D'],['C','E'],['D','E']].map(([from,to])=>({from,to})));
  for(const n of value.nodes)Object.assign(n.rows[0],{source_kind:'inline',code:'%put '+n.id+';',analysis:{has_code:true,lines:1,sections:[]}});
  value.egp=f.ref('connection.egp');f.setImported(value);await f.upload(f.$('graph-import'),'branch.graph.json');f.snapshot.windows=true;f.w.PySASGraph.update(f.snapshot,'graph');
  const card=id=>f.$('graph-nodes').querySelector(`[data-graph-node="${id}"]`),click=(id,extras={})=>card(id).querySelector('[data-graph-focus]').dispatchEvent(new f.w.MouseEvent('click',{bubbles:true,...extras}));
  const context=id=>(id?card(id):f.$('graph-canvas')).dispatchEvent(new f.w.MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:400,clientY:300}));
  const selected=()=>[...f.$('graph-nodes').querySelectorAll('.selected')].map(el=>el.dataset.graphNode);
  return {...f,card,click,context,selected};
}

function graphClipboardEvent(window,target,type,clipboard){
  const event=new window.Event(type,{bubbles:true,cancelable:true});
  Object.defineProperty(event,'clipboardData',{value:{
    getData:format=>format==='text/plain'?clipboard.text:'',
    setData:(format,value)=>{assert.equal(format,'text/plain');clipboard.text=value;}
  }});
  target.dispatchEvent(event);
  return event;
}

test('copy and paste retain only internal links and assign fresh IDs throughout a graph card',()=>{
  const inner=h.graphCard('Nested',450,100);
  inner.graph.nodes=[node('InnerA'),node('InnerB')];
  inner.graph.edges=[{from:'InnerA',to:'InnerB'}];
  const a=node('A',100,70);
  Object.assign(a.rows[0],{source_kind:'inline',code:'%put original;',analysis:{lines:1}});
  const original=graph([a,inner,node('Outside')],[{from:'A',to:inner.id},{from:inner.id,to:'Outside'}]);
  const fragment=h.readCards(h.copyCards(original,['A',inner.id]));
  assert.equal(fragment.nodes[0].rows[0].analysis,undefined);
  assert.deepEqual(fragment.edges,[{from:'A',to:inner.id}]);

  const pasted=h.placeCards(original,[inner.id],fragment,{x:200,y:300});
  const [copy,nested]=pasted.nodes,[first,second]=nested.graph.nodes;
  assert.deepEqual([copy.x,copy.y,nested.x,nested.y],[200,300,550,330]);
  assert.equal(copy.rows[0].code,'%put original;');
  assert.notEqual(copy.id,a.id);
  assert.notEqual(copy.rows[0].id,a.rows[0].id);
  assert.notEqual(nested.graph.id,inner.graph.id);
  assert.notEqual(first.id,'InnerA');
  assert.deepEqual(nested.graph.edges,[{from:first.id,to:second.id}]);
  assert.deepEqual(pasted.edges,[{from:copy.id,to:nested.id}]);
  assert.equal(inner.graph.nodes.length,2);
  assert.equal(h.readCards('regular text'),null);
});

test('clipboard events and menus transfer cards between graph levels and separate workbenches',async t=>{
  const origin=await selectionFixture(t),target=harness(t);
  await target.start();
  const clipboard={text:''};
  Object.defineProperty(target.w.navigator,'clipboard',{value:{
    readText:async()=>clipboard.text,writeText:async text=>{clipboard.text=text;}
  }});
  origin.click('A');
  origin.click('B',{shiftKey:true});
  assert.equal(graphClipboardEvent(origin.w,origin.card('A'),'copy',clipboard).defaultPrevented,true);

  target.$('graph-add-graph').click();
  target.$('graph-enter-group').click();
  await settle(()=>target.$('graph-loading').hidden);
  assert.equal(graphClipboardEvent(target.w,target.$('graph-canvas'),'paste',clipboard).defaultPrevented,true);
  await settle(()=>target.nodes().length===2);
  let group=(await target.save()).nodes[0];
  const [a,b]=group.graph.nodes;
  assert.equal(a.name,'A');
  assert.notEqual(a.id,'A');
  assert.deepEqual(group.graph.edges,[{from:a.id,to:b.id}]);

  const menu=target.$('graph-context-menu');
  const context=element=>element.dispatchEvent(new target.w.MouseEvent('contextmenu',{
    bubbles:true,cancelable:true,clientX:480,clientY:430
  }));
  context(target.nodes()[0]);
  menu.querySelector('[data-graph-context="copy"]').click();
  await settle(()=>target.$('graph-status').textContent==='2 cards copied.');
  target.$('graph-parent').click();
  context(target.$('graph-canvas'));
  menu.querySelector('[data-graph-context="paste"]').click();
  await settle(()=>target.nodes().length===3);
  assert.deepEqual((await target.save()).nodes.map(node=>node.name),[group.name,'A','B']);
  target.$('graph-undo').click();
  assert.equal(target.nodes().length,1);
  assert.equal(target.requests.some(request=>request.url==='/api/submit'),false);
});

test('pasting into a text editor is left to the browser',async t=>{
  const {w,$,start,add,nodes,requests}=harness(t);
  await start();
  add('Editor');
  const value=graph([node('A')]);
  const clipboard={text:h.copyCards(value,['A'])};
  const field=$('graph-task-name');
  assert.equal(graphClipboardEvent(w,field,'paste',clipboard).defaultPrevented,false);
  assert.equal(graphClipboardEvent(w,field,'copy',clipboard).defaultPrevented,false);
  assert.equal(nodes().length,1);
  assert.equal(requests.some(request=>request.url==='/api/task-graph-refresh'),false);
});

test('right-click preserves a multi-selection and distinguishes immediate prerequisites from all dependencies',async t=>{
  const {$,click,context,selected}=await selectionFixture(t);
  click('E');context('E');assert.equal($('graph-context-menu').hidden,false);assert.match($('graph-context-count').textContent,/1 selected/);
  $('graph-context-menu').querySelector('[data-graph-related="direct"]').click();assert.deepEqual(selected(),['C','D','E']);assert.equal($('graph-context-menu').hidden,true);
  context('C');assert.deepEqual(selected(),['C','D','E']);$('graph-context-menu').querySelector('[data-graph-related="all"]').click();assert.deepEqual(selected(),'ABCDE'.split(''));
  context('A');$('graph-context-menu').querySelector('[data-graph-related="downstream"]').click();assert.equal(selected().length,5);
  click('B');context('D');assert.deepEqual(selected(),['D']);$('graph-context-menu').querySelector('[data-graph-related="downstream"]').click();assert.deepEqual(selected(),['D','E']);
});

test('Run selected submits exactly the chosen IDs and warns about omitted prerequisites',async t=>{
  const {w,$,click,context,selected,requests}=await selectionFixture(t);click('C');click('E',{shiftKey:true});context('E');
  assert.deepEqual(selected(),['C','E']);assert.match($('graph-context-menu').querySelector('.taskgraph-context-note').textContent,/2 unselected prerequisites/);assert.equal($('graph-run-selected').disabled,false);
  $('graph-run-selected').click();await settle(()=>requests.some(r=>r.url==='/api/submit'));const submitted=requests.find(r=>r.url==='/api/submit');
  assert.deepEqual(submitted.data.task_ids,['C','E']);assert.equal(submitted.data.task_id,undefined);assert.equal(submitted.data.graph.nodes.length,5);assert.equal($('page-overview').hidden,true);assert.equal($('page-graph').hidden,false);assert.equal($('graph-context-menu').hidden,true);
  assert.equal(requests.some(r=>r.url==='/inspect'),false);
});

test('selected runs allow an unrelated incomplete draft and reject overlapping active scopes',async t=>{
  const {w,$,click,context,rows,input,requests,snapshot}=await selectionFixture(t);
  click('A');$('graph-nodes').querySelector('[data-graph-node="A"] [data-edit-task]').click();input(rows()[0].querySelector('textarea'),'');await settle(()=>!$('graph-save').disabled);
  $('graph-close-drawer').click();click('C');context('C');assert.equal($('graph-run').disabled,true);assert.equal($('graph-run-selected').disabled,false);
  snapshot.commands=[{id:'active',action:'task-graph',graph_id:'example',graph_task_ids:['A','D'],status:'RUNNING',started:1,tasks:{}}];w.PySASGraph.update(snapshot,'graph');assert.equal($('graph-run-selected').disabled,false);
  snapshot.commands[0].graph_task_ids=['C','D'];w.PySASGraph.update(snapshot,'graph');assert.equal($('graph-run-selected').disabled,true);assert.match($('graph-run-selected').title,/already running/);
  snapshot.commands=[];w.PySASGraph.update(snapshot,'graph');$('graph-run-selected').click();await settle(()=>requests.some(r=>r.url==='/api/submit'));assert.deepEqual(requests.find(r=>r.url==='/api/submit').data.task_ids,['C']);
});

test('blank canvas click clears nodes, links, drawer and menus; panning retains the selection',async t=>{
  const {w,$,click,context,selected,pointer}=await selectionFixture(t);click('B');click('D',{shiftKey:true});context('D');
  pointer('pointerdown',$('graph-canvas'),700,500);pointer('pointermove',$('graph-canvas'),730,530);pointer('pointerup',$('graph-canvas'),730,530);$('graph-canvas').click();assert.deepEqual(selected(),['B','D']);assert.equal($('graph-context-menu').hidden,true);
  $('graph-home-menu').querySelector('summary').click();$('graph-arrange-menu').querySelector('summary').click();assert.equal($('graph-arrange-menu').open,true);
  $('graph-canvas').click();assert.deepEqual(selected(),[]);for(const id of ['graph-home-menu','graph-arrange-menu','graph-align-menu'])assert.equal($(id).open,false);assert.equal(w.document.activeElement,$('graph-canvas'));
  $('graph-edges').querySelector('[data-graph-edge]').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));assert.equal($('graph-drawer').hidden,false);assert.ok($('graph-edges').querySelector('.selected'));
  $('graph-canvas').click();assert.equal($('graph-drawer').hidden,true);assert.equal($('graph-edges').querySelector('.selected'),null);assert.deepEqual(selected(),[]);
  click('C');$('graph-connect').click();assert.ok($('graph-nodes').querySelector('.link-source'));$('graph-canvas').click();assert.equal($('graph-nodes').querySelector('.link-source'),null);assert.deepEqual(selected(),[]);
});

test('context actions support Shift+F10, arrow navigation, Escape and editing the chosen card',async t=>{
  const {w,$,click,card,key}=await selectionFixture(t);click('B');key(card('B').querySelector('[data-graph-focus]'),'F10',{shiftKey:true});
  assert.equal($('graph-context-menu').hidden,false);assert.equal(w.document.activeElement,$('graph-run-selected'));
  key(w.document.activeElement,'ArrowDown');assert.equal(w.document.activeElement.dataset.graphRelated,'all');key(w.document.activeElement,'End');assert.equal(w.document.activeElement.dataset.graphContext,'delete');
  key(w.document.activeElement,'Escape');assert.equal($('graph-context-menu').hidden,true);assert.equal(w.document.activeElement,$('graph-canvas'));
  key(card('B').querySelector('[data-graph-focus]'),'ContextMenu');$('graph-context-menu').querySelector('[data-graph-context="edit"]').click();assert.equal($('graph-task-name').value,'B');assert.equal($('graph-drawer').hidden,false);
});

test('Alt H G A opens Align, A arranges, and View owns zoom; Escape walks back through menus',async t=>{
  const {w,$,key,save,click,selected}=await selectionFixture(t);
  w.HTMLElement.prototype.getClientRects=function(){if(this.closest('[hidden],[inert]'))return [];for(let p=this.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS'&&!p.open&&!p.querySelector('summary').contains(this))return [];return [this.getBoundingClientRect()];};
  w.HTMLElement.prototype.getBoundingClientRect=()=>({left:300,top:80,right:540,bottom:110,width:240,height:30});w.HTMLElement.prototype.scrollIntoView=()=>{};
  w.eval(fs.readFileSync(path.join(root,'ui/keyboard.js'),'utf8'));
  const type=letter=>key(w.document.activeElement||w.document.body,letter),badges=()=>[...w.document.querySelectorAll('.keytip:not([hidden])')].map(el=>el.textContent);
  key(w.document.body,'Alt');w.document.body.dispatchEvent(new w.KeyboardEvent('keyup',{bubbles:true,cancelable:true,key:'Alt'}));assert.ok(badges().includes('H'));assert.ok(badges().includes('W'));
  type('h');assert.equal($('graph-home-menu').open,true);assert.ok(badges().includes('G'));assert.equal(badges().includes('L'),false);
  type('g');assert.equal($('graph-arrange-menu').open,true);assert.deepEqual(badges(),['A','F']);type('a');assert.equal($('graph-align-menu').open,true);assert.ok(badges().includes('A'));
  type('Escape');assert.equal($('graph-align-menu').open,false);assert.deepEqual(badges(),['A','F']);type('a');type('a');assert.equal(w.PySASKeys.active,false);assert.equal($('graph-home-menu').open,false);
  const arranged=await save();assert.ok(arranged.nodes[0].x<arranged.nodes[1].x);assert.equal($('graph-arrange').closest('[data-keytip-menu]').id,'graph-align-menu');assert.equal($('graph-fit').closest('[data-keytip-menu]').id,'graph-arrange-menu');
  w.PySASKeys.show();type('w');assert.deepEqual(badges(),['I','O','R','C']);const zoom=arranged.viewport.zoom;type('i');assert.ok((await save()).viewport.zoom>zoom);assert.equal($('graph-view-menu').open,false);
  w.PySASKeys.show();type('h');assert.ok(badges().includes('U'));type('Escape');assert.equal($('graph-home-menu').open,false);assert.ok(badges().includes('H'));type('Escape');assert.equal(w.PySASKeys.active,false);
  w.PySASKeys.show();assert.ok(badges().includes('F'));type('f');assert.equal($('graph-file-menu').open,true);assert.ok(badges().includes('O'));assert.ok(badges().includes('R'));type('Escape');assert.equal($('graph-file-menu').open,false);type('Escape');
  click('B');$('graph-home-menu').querySelector('summary').click();key($('graph-home-menu').querySelector('summary'),'ArrowDown');assert.equal(w.document.activeElement,$('graph-undo'));key(w.document.activeElement,'End');assert.equal(w.document.activeElement,$('graph-arrange-menu').querySelector('summary'));key(w.document.activeElement,'ArrowRight');assert.equal(w.document.activeElement,$('graph-align-menu').querySelector('summary'));
  $('graph-canvas').click();assert.deepEqual(selected(),[]);assert.equal($('graph-home-menu').open,false);
});

test('graph cards contain independent canvases with breadcrumbs, viewport state and whole-document undo',async t=>{
  const {w,$,start,add,inline,nodes,input,save,key,pointer}=harness(t);await start();add('Outer source');await inline();$('graph-close-drawer').click();
  $('graph-add-graph').click();input('graph-task-name','Extract workflow');const parent=nodes().at(-1).dataset.graphNode;assert.equal($('graph-group-panel').hidden,false);assert.equal($('graph-task-sources').hidden,true);
  $('graph-enter-group').click();assert.match($('graph-loading-text').textContent,/Opening Extract workflow/);await settle(()=>$('graph-loading').hidden);assert.equal(nodes().length,0);assert.equal($('graph-breadcrumbs').hidden,false);assert.match($('graph-level-path').textContent,/Extract workflow/);
  add('Inner source');await inline('%put inner;');$('graph-close-drawer').click();pointer('pointerdown',$('graph-canvas'),700,500);pointer('pointermove',$('graph-canvas'),730,540);pointer('pointerup',$('graph-canvas'),730,540);$('graph-canvas').click();
  const inner=(await save()).nodes.find(n=>n.id===parent).graph;assert.equal(inner.nodes.length,1);const viewport=inner.viewport;
  $('graph-add-graph').click();input('graph-task-name','Inner graph');$('graph-enter-group').click();await settle(()=>$('graph-loading').hidden);add('Deep source');await inline('%put deep;');$('graph-close-drawer').click();
  assert.match($('graph-level-path').textContent,/Extract workflow.*Inner graph/);key($('graph-canvas'),'Backspace',{altKey:true});assert.equal(nodes().length,2);assert.equal($('graph-title').textContent,'Extract workflow');
  $('graph-level-path').querySelector('[data-graph-level="0"]').click();assert.equal(nodes().length,2);assert.equal($('graph-breadcrumbs').hidden,true);
  nodes()[1].querySelector('[data-graph-focus]').dispatchEvent(new w.MouseEvent('dblclick',{bubbles:true}));await settle(()=>$('graph-loading').hidden);assert.equal($('graph-title').textContent,'Extract workflow');assert.deepEqual((await save()).nodes[1].graph.viewport,viewport);
  $('graph-undo').click();assert.equal($('graph-title').textContent,'Extract workflow');const restored=await save();assert.equal(restored.nodes[0].name,'Outer source');assert.equal(restored.nodes[1].graph.nodes[1].graph.nodes[0].rows[0].code,'');
  $('graph-redo').click();assert.equal((await save()).nodes[1].graph.nodes[1].graph.nodes[0].rows[0].code,'%put deep;');
});

test('nested graph copies preserve local IDs and links but isolate edits and clean every source level',()=>{
  const group=h.graphCard('Reusable'),a=node('A'),b=node('B');group.graph.nodes=[a,b];group.graph.edges=[{from:'A',to:'B'}];a.rows[0].source_kind='inline';a.rows[0].code='%put original;';a.rows[0].analysis={has_code:true,lines:1};
  const original=graph([group,node('A')]),copy=h.duplicate(original,group.id);h.validate(copy);assert.notEqual(copy.nodes[2].id,group.id);assert.notEqual(copy.nodes[2].graph.id,group.graph.id);assert.deepEqual(copy.nodes[2].graph.edges,group.graph.edges);
  copy.nodes[2].graph.nodes[0].rows[0].code='%put copy;';assert.equal(copy.nodes[0].graph.nodes[0].rows[0].code,'%put original;');assert.equal(h.clean(copy).nodes[0].graph.nodes[0].rows[0].analysis,undefined);
  assert.equal(h.effectiveAt({...original,egp:{name:'parent.egp'}},[group.id]).egp.name,'parent.egp');group.graph.inherit_connection=false;group.graph.egp={name:'inner.egp'};assert.equal(h.effectiveAt(original,[group.id]).egp.name,'inner.egp');
});

async function nestedFixture(t){
  const f=harness(t);await f.start();const left=h.graphCard('Left'),right=h.graphCard('Right');left.id='Left';right.id='Right';
  for(const group of [left,right]){const n=node('A');Object.assign(n.rows[0],{id:'same_source',source_kind:'inline',code:'%put '+group.name+';',analysis:{has_code:true,lines:1,sections:[]}});group.graph.nodes=[n];}
  const value=graph([left,right]);value.egp=f.ref('connection.egp');f.setImported(value);await f.upload(f.$('graph-import'),'nested.graph.json');f.snapshot.windows=true;f.w.PySASGraph.update(f.snapshot,'graph');return f;
}

test('source editors with repeated local IDs stay isolated across navigation and late background analysis',async t=>{
  const {w,$,nodes,rows,input,save,setDefer}=await nestedFixture(t);nodes()[0].querySelector('[data-open-graph]').click();await settle(()=>$('graph-loading').hidden);nodes()[0].querySelector('[data-edit-task]').click();
  let finish,entered=false;setDefer('/api/stream-analyze',data=>{entered=true;return new Promise(resolve=>finish=()=>resolve({has_code:true,lines:1,sections:[],section_issues:[]}));});
  input(rows()[0].querySelector('textarea'),'%put changed_left;');await settle(()=>entered);$('graph-parent').click();nodes()[1].querySelector('[data-open-graph]').click();await settle(()=>$('graph-loading').hidden);nodes()[0].querySelector('[data-edit-task]').click();assert.equal(rows()[0].querySelector('textarea').value,'%put Right;');
  finish();await settle(()=>!$('graph-save').disabled);assert.equal(rows()[0].querySelector('textarea').value,'%put Right;');const saved=await save();assert.equal(saved.nodes[0].graph.nodes[0].rows[0].code,'%put changed_left;');assert.equal(saved.nodes[1].graph.nodes[0].rows[0].code,'%put Right;');
});

test('running an inner graph sends its root document and graph path; ancestor scopes block overlaps',async t=>{
  const {w,$,nodes,requests,snapshot}=await nestedFixture(t);nodes()[0].querySelector('[data-open-graph]').click();await settle(()=>$('graph-loading').hidden);assert.equal($('graph-run').disabled,false);
  snapshot.commands=[{id:'running',action:'task-graph',graph_id:'example',graph_task_ids:['Right'],status:'RUNNING',started:1,tasks:{}}];w.PySASGraph.update(snapshot,'graph');assert.equal($('graph-run').disabled,false);
  snapshot.commands[0].graph_task_ids=['Left'];w.PySASGraph.update(snapshot,'graph');assert.equal($('graph-run').disabled,true);
  snapshot.commands=[];w.PySASGraph.update(snapshot,'graph');$('graph-run').click();await settle(()=>requests.some(r=>r.url==='/api/submit'));const sent=requests.find(r=>r.url==='/api/submit').data;assert.deepEqual(sent.graph_path,['Left']);assert.equal(sent.graph.nodes.length,2);assert.equal(sent.graph.id,'example');assert.equal(sent.task_ids,undefined);
});

test('graph card reuse loads an independent JSON copy, and nested runs show their qualified state',async t=>{
  const {w,$,nodes,upload,setImported,save,snapshot}=await nestedFixture(t);nodes()[0].querySelector('[data-edit-task]').click();
  const replacement=graph([node('Replacement')]);replacement.nodes[0].rows=[];setImported(replacement);await upload($('graph-child-import'),'workflow.graph.json');await settle(()=>$('graph-child-status').textContent.includes('graph copy ready'));
  let saved=await save();assert.equal(saved.nodes[0].name,'Left');assert.equal(saved.nodes[0].graph.nodes[0].id,'Replacement');assert.equal(saved.nodes[1].graph.nodes[0].id,'A');assert.notEqual(saved.nodes[0].graph.id,replacement.id);
  $('graph-undo').click();saved=await save();assert.equal(saved.nodes[0].graph.nodes[0].id,'A');
  nodes()[0].querySelector('[data-open-graph]').click();await settle(()=>$('graph-loading').hidden);snapshot.commands=[{id:'root-run',action:'task-graph',graph_id:'example',status:'RUNNING',started:1,tasks:{hashed:{key:'hashed',node_path:['Left','A'],kind:'task',status:'RUNNING',started:1}}}];w.PySASGraph.update(snapshot,'graph');assert.ok(nodes()[0].classList.contains('task-running'));
  $('graph-parent').click();snapshot.commands[0].tasks.Left={key:'Left',node_path:['Left'],kind:'graph',status:'RUNNING',started:1};w.PySASGraph.update(snapshot,'graph');assert.ok(nodes()[0].classList.contains('task-running'));assert.equal(nodes()[1].classList.contains('task-running'),false);
});

test('saving an inner level to JSON keeps the parent identity and inherited connection',async t=>{
  const {$,nodes,saves,save}=await nestedFixture(t);nodes()[0].querySelector('[data-open-graph]').click();await settle(()=>$('graph-loading').hidden);$('graph-save-level').click();await settle(()=>saves.length&&!$('graph-save-level').disabled);
  const copy=saves[0];assert.equal(copy.name,'Left');assert.equal(copy.egp.name,'connection.egp');assert.notEqual(copy.id,'example');assert.equal(copy.inherit_connection,undefined);
  assert.equal((await save()).id,'example');assert.equal($('graph-title').textContent,'Left');assert.equal($('graph-save').textContent,'Save full graph JSON…');
});

test('a graph copy completing after entering its canvas rebinds editing to the copied graph',async t=>{
  const {$,nodes,add,inline,setXHR,upload,save}=await nestedFixture(t);nodes()[0].querySelector('[data-edit-task]').click();
  let finish;setXHR((url,file,done)=>{finish=done;});await upload($('graph-child-import'),'library.graph.json');await settle(()=>finish);$('graph-enter-group').click();assert.equal(nodes()[0].dataset.graphNode,'A');
  const replacement=graph([node('Replacement')]);finish({graph:replacement});await settle(()=>!$('graph-save').disabled&&nodes()[0]?.dataset.graphNode==='Replacement');assert.equal($('graph-title').textContent,'Left');
  add('After copy');await inline('%put attached_to_copy;');const saved=await save();assert.equal(saved.nodes[0].graph.nodes.length,2);assert.equal(saved.nodes[0].graph.nodes[1].rows[0].code,'%put attached_to_copy;');assert.equal(saved.nodes[1].graph.nodes[0].id,'A');
});

test('a plain pointer click selects the card and Open graph survives the click without pointer capture',async t=>{
  const {w,$,nodes,pointer}=await nestedFixture(t);
  const canvas=$('graph-canvas');
  let captured=false;
  canvas.setPointerCapture=()=>{captured=true;};
  function pointerClick(button){
    captured=false;
    pointer('pointerdown',button,125,125);
    const recipient=captured?canvas:button;
    pointer('pointerup',recipient,125,125);
    recipient.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
    assert.equal(captured,false);
  }
  const main=nodes()[0].querySelector('[data-graph-focus]');
  pointerClick(main);
  assert.equal(main.getAttribute('aria-pressed'),'true');
  pointerClick(nodes()[0].querySelector('[data-open-graph]'));
  assert.equal($('graph-loading').hidden,false);
  await settle(()=>$('graph-loading').hidden);
  assert.equal($('graph-title').textContent,'Left');
  assert.equal(nodes()[0].dataset.graphNode,'A');
});

test('keyboard focus, multi-selection, moving cards and panning are independent',async t=>{
  const {w,$,card,click,selected,key,save}=await selectionFixture(t);
  const baseline=await save();
  click('A');
  const press=(value,options)=>key(w.document.activeElement,value,options);
  press('ArrowRight');
  assert.equal(w.document.activeElement.closest('[data-graph-node]'),card('B'));
  assert.deepEqual(selected(),['A']);
  press(' ');
  assert.deepEqual(selected(),['A','B']);
  press('ArrowRight');
  assert.deepEqual(selected(),['A','B']);
  press('ArrowDown',{ctrlKey:true});
  const moved=await save();
  assert.deepEqual(moved.nodes.map(n=>n.y),baseline.nodes.map((n,i)=>n.y+(i<2?10:0)));
  key(card('C').querySelector('[data-graph-focus]'),'ArrowLeft',{altKey:true});
  const panned=await save();
  assert.ok(panned.viewport.x>moved.viewport.x);
  assert.deepEqual(panned.nodes,moved.nodes);
  key(card('C').querySelector('[data-graph-focus]'),'Escape');
  assert.deepEqual(selected(),[]);
  assert.equal(w.document.activeElement,$('graph-canvas'));
});

test('opening a graph JSON shows feedback above the canvas after the File menu closes',async t=>{
  const {$,start,setXHR,upload}=harness(t);await start();
  const target=graph([node('A')]);target.name='Saved workflow';
  $('graph-file-menu').open=true;
  let finish;
  setXHR((url,file,done)=>{finish=done;});
  await upload($('graph-import'),'saved.graph.json');
  await settle(()=>finish);
  $('graph-canvas').click();
  assert.equal($('graph-file-menu').open,false);
  assert.equal($('graph-loading').hidden,false);
  assert.equal($('graph-nodes').getAttribute('aria-busy'),'true');
  finish({graph:target});
  await settle(()=>$('graph-loading').hidden);
  assert.equal($('graph-title').textContent,'Saved workflow');
  assert.equal($('graph-nodes').getAttribute('aria-busy'),'false');
});

test('Inspect opens the exact card folder and Continue targets a failed graph while its sibling runs',async t=>{
  const {w,$,nodes,snapshot,requests,key}=await nestedFixture(t);
  const left='tasks/schedules/run/tasks/task_Left',right='tasks/schedules/run/tasks/task_Right';
  snapshot.commands=[{id:'parent',action:'task-graph',graph_id:'example',status:'RUNNING',started:1,tasks:{
    Left:{node_path:['Left'],kind:'graph',status:'FAILED',path:left,elapsed:24},
    Right:{node_path:['Right'],kind:'graph',status:'RUNNING',path:right},
    A:{node_path:['Left','A'],kind:'task',status:'FAILED',path:left+'/node_001'},
    RightA:{node_path:['Right','A'],kind:'task',status:'RUNNING',path:right+'/node_001'},
  }}];
  w.PySASGraph.update(snapshot,'graph');
  nodes()[0].querySelector('[data-inspect-card]').click();
  assert.equal(requests.at(-1).path,left);
  nodes()[0].querySelector('[data-open-graph]').click();
  await settle(()=>$('graph-loading').hidden);
  nodes()[0].querySelector('[data-inspect-card]').click();
  assert.equal(requests.at(-1).path,left+'/node_001');
  $('graph-parent').click();
  key(nodes()[0].querySelector('[data-graph-focus]'),'F10',{shiftKey:true});
  const button=$('graph-context-menu').querySelector('[data-graph-context="continue"]');
  assert.equal(button.hidden,false);
  button.click();
  const request=requests.at(-1);
  assert.deepEqual(request.data,{path:left,mode:'graph-continue'});
  assert.equal(request.options.overview,false);
  assert.equal(request.options.graphRun.elapsed_base,24);
  const continued='tasks/schedules/continued';
  snapshot.commands.unshift({id:'resumed',action:'task-graph',graph_id:'example',graph_card_scope:true,graph_run_path:['Left'],
    status:'SUCCESS',started:2,path:continued,tasks:{A:{node_path:['Left','A'],kind:'task',status:'SUCCESS',path:continued+'/node_001'}}});
  w.PySASGraph.update(snapshot,'graph');
  nodes()[0].querySelector('[data-inspect-card]').click();
  assert.equal(requests.at(-1).path,continued);
  assert.equal($('page-graph').hidden,false);
});

test('critical path follows dependencies through nested graphs and waits for every task timing',()=>{
  const inner=h.graphCard('Stages');
  inner.graph.nodes=[node('Extract'),node('Transform')];
  inner.graph.edges=[{from:'Extract',to:'Transform'}];
  const value=graph([inner,node('Transform'),node('Save')],[
    {from:inner.id,to:'Save'},{from:'Transform',to:'Save'}
  ]);
  const elapsed=new Map([
    ['Stages/'+inner.id+'/Extract',90],['Stages/'+inner.id+'/Transform',40],
    ['Stages/Transform',100],['Stages/Save',30]
  ]);
  assert.equal(h.criticalPath(value,['Stages'],path=>elapsed.get(path.join('/'))),160);
  elapsed.set('Stages/Transform',180);
  assert.equal(h.criticalPath(value,['Stages'],path=>elapsed.get(path.join('/'))),210);
  elapsed.delete('Stages/Transform');
  assert.equal(h.criticalPath(value,['Stages'],path=>elapsed.get(path.join('/'))),null);
  assert.equal(h.criticalPath(graph(),[],()=>0),null);
});

test('graph card shows the saved and live critical path separately from a partial attempt',async t=>{
  const {w,$,snapshot,start,ref,nodes,upload,setImported,setDefer,requests}=harness(t);
  await start();
  const group=h.graphCard('Reports'),incomplete=h.graphCard('Incomplete');
  group.id='Reports';
  group.graph.nodes=[node('Extract'),node('Summarize'),node('Independent'),node('Save')];
  group.graph.edges=[{from:'Extract',to:'Summarize'},{from:'Summarize',to:'Save'},{from:'Independent',to:'Save'}];
  incomplete.id='Incomplete';
  incomplete.graph.nodes=[node('Extract')];
  const value=graph([group,incomplete]);
  value.egp=ref('connection.egp');
  const records=[
    [['Reports'],30,500,'card'],
    [['Reports','Extract'],90,250,'card'],
    [['Reports','Summarize'],45,350,'card'],
    [['Reports','Independent'],120,375,'card'],
    [['Reports','Save'],30,500,'card'],
    [['Incomplete','Extract'],600,500,'name']
  ].map(([path,elapsed,finished,match])=>{
    const success={status:'SUCCESS',elapsed,finished,match,path:'tasks/schedules/'+path.join('/')};
    return {path,success,latest:match==='card'?success:null};
  });
  setDefer('/api/task-graph-history',()=>({cards:records}));
  snapshot.now=600;
  setImported(value);
  await upload($('graph-import'),'reports.graph.json');
  const summary=()=>nodes()[0]?.querySelector('.taskgraph-source-summary');
  await settle(()=>summary()?.textContent.includes('Critical path'));
  assert.match(summary().textContent,/Critical path 165s/);
  assert.match(nodes()[0].querySelector('.taskgraph-node-status').textContent,/Last success 30s/);
  assert.doesNotMatch(nodes()[1].textContent,/Critical path/);
  const query=requests.find(request=>request.url==='/api/task-graph-history'&&request.data.graph_id===value.id);
  assert.ok(query.data.cards.some(card=>card.path.join('/')==='Reports/Save'));

  snapshot.commands=[
    {id:'latest',action:'task-graph',graph_id:value.id,status:'SUCCESS',started:510,graph_run_path:['Reports'],
      tasks:{save:{kind:'task',node_path:['Reports','Save'],status:'SUCCESS',elapsed:50,finished:560}}},
    {id:'failed',action:'task-graph',graph_id:value.id,status:'FAILED',started:505,graph_run_path:['Reports'],
      tasks:{extract:{kind:'task',node_path:['Reports','Extract'],status:'SAS_ERROR',elapsed:1,finished:506}}}
  ];
  w.PySASGraph.update(snapshot,'graph');
  assert.match(summary().textContent,/Critical path 185s/);
});

test('reopening a graph shows its live card and saved success with elapsed time and date',async t=>{
  const {w,$,snapshot,start,ref,nodes,upload,setImported,setDefer,requests}=harness(t);
  await start();
  snapshot.now=1700000000;snapshot.windows=true;
  const monthly=graph([node('Report')]);monthly.name='Monthly';monthly.egp=ref('connection.egp');
  const previous={status:'SUCCESS',elapsed:87,finished:snapshot.now-10800,path:'tasks/schedules/saved/tasks/task_Report',match:'card'};
  setDefer('/api/task-graph-history',()=>({cards:[{path:['Report'],success:previous,latest:previous}]}));
  snapshot.commands=[{id:'live',action:'task-graph',graph_id:monthly.id,status:'RUNNING',started:snapshot.now-2,tasks:{Report:{status:'RUNNING',path:'tasks/schedules/live/tasks/task_Report'}}}];
  setImported(monthly);await upload($('graph-import'),'monthly.graph.json');
  const status=()=>nodes()[0]?.querySelector('.taskgraph-node-status');
  await settle(()=>status()?.querySelector('time'));
  assert.match(status().textContent,/RUNNING.*Last success 87s 3 hours ago/);
  const timestamp=status().querySelector('time').dateTime;
  assert.equal(timestamp,new Date(previous.finished*1000).toISOString());
  setImported({...graph([node('Different')]),id:'other',name:'Other'});await upload($('graph-import'),'other.graph.json');
  assert.equal($('graph-title').textContent,'Other');assert.doesNotMatch(status().textContent,/RUNNING|Last success/);
  setImported(monthly);await upload($('graph-import'),'monthly.graph.json');
  assert.match(status().textContent,/RUNNING.*Last success 87s 3 hours ago/);
  snapshot.commands=[];w.PySASGraph.update(snapshot,'graph');
  assert.match(status().textContent,/Last success 87s 3 hours ago/);
  nodes()[0].querySelector('[data-inspect-card]').click();assert.equal(requests.at(-1).path,previous.path);
});

test('Windows Browse shows the original SAS path and Edit rereads its current sections',async t=>{
  const {w,$,start,add,rows,nodes,change,save,snapshot,requests,uploads,sourceInfo}=harness(t);
  await start();snapshot.windows=true;add('SAS source');
  rows()[0].querySelector('[data-source-action="browse"]').click();
  await settle(()=>rows()[0].textContent.includes('linked.sas'));
  const saved=await save();
  const original='C:/code/linked.sas';
  assert.equal(saved.nodes[0].rows[0].file.origin_path,original);
  assert.equal(nodes()[0].querySelector('.taskgraph-source-summary').textContent,original);
  assert.equal(rows()[0].querySelector('.source-original-path').textContent,original);
  assert.deepEqual(requests.find(r=>r.url==='/api/task-graph-browse').data,{suffix:'.sas'});
  assert.deepEqual(uploads,[]);
  change(rows()[0].querySelector('[data-unit-field="mode"]'),'section');
  const section=rows()[0].querySelector('[data-unit-section="Extract"]');
  section.checked=true;
  section.dispatchEvent(new w.Event('change',{bubbles:true}));
  await save();
  $('graph-close-drawer').click();
  sourceInfo.set('linked.sas',{sections:['Latest'],sha256:'c'.repeat(64)});
  nodes()[0].querySelector('[data-edit-task]').click();
  await settle(()=>!!rows()[0].querySelector('[data-unit-section="Latest"]'));
  assert.equal(rows()[0].querySelector('[data-unit-section="Extract"]'),null);
  assert.match(rows()[0].textContent,/Unavailable sections: Extract/);
  assert.deepEqual(requests.filter(r=>r.url==='/api/task-graph-source').at(-1).data,{path:original,name:'linked.sas'});
  assert.doesNotMatch($('graph-save-state').textContent,/Unsaved/);
  assert.equal($('graph-run-task').disabled,false);
  $('graph-run-task').click();
  await settle(()=>requests.some(r=>r.url==='/api/submit'));
  const submission=requests.find(r=>r.url==='/api/submit').data.graph.nodes[0].rows[0];
  assert.deepEqual(submission.sections,['Extract']);
  assert.equal(submission.file.origin_path,original);
});

test('auto-click requests Windows input only for a hover that stays on the focused card',async t=>{
  const {w,$,snapshot,start,pointer,requests,setDefer}=harness(t);
  await start();
  const panel=$('graph-auto-click'),pad=$('graph-auto-click-pad'),timers=new Map();
  let focused=true,hidden=false,hit=pad,nextTimer=0,domClicks=0;
  w.document.hasFocus=()=>focused;
  Object.defineProperty(w.document,'hidden',{get:()=>hidden});
  w.document.elementFromPoint=()=>hit;
  w.setInterval=(callback,delay)=>{assert.equal(delay,5000);timers.set(++nextTimer,callback);return nextTimer;};
  w.clearInterval=id=>timers.delete(id);
  w.document.addEventListener('click',()=>domClicks++,true);
  const enter=(target=pad,pointerType='mouse')=>pointer('pointerenter',target,40,40,{pointerType});
  const count=()=>$('graph-auto-click-count').textContent;
  const sends=()=>requests.filter(r=>r.url==='/api/graph-auto-click'&&r.data.ticket).length;
  assert.equal(panel.hidden,true);
  $('graph-auto-click-toggle').click();
  assert.equal(panel.hidden,false);
  assert.match(pad.textContent,/Open the PySAS Windows app/);
  enter();assert.equal(timers.size,0);
  snapshot.graph_auto_click=true;
  enter($('graph-canvas'));enter(pad,'touch');
  assert.equal(timers.size,0);
  enter();enter();
  assert.equal(timers.size,1);
  assert.equal(count(),'0 Windows clicks');
  const tick=[...timers.values()][0];
  const clicksBeforeTick=domClicks;
  await tick();
  assert.equal(count(),'1 Windows click');assert.equal(sends(),1);assert.equal(domClicks,clicksBeforeTick);
  pointer('pointerleave',pad,450,40,{pointerType:'mouse'});
  assert.equal(timers.size,0);
  await tick();assert.equal(count(),'1 Windows click');assert.equal(sends(),1);
  enter();
  const beforeBlur=[...timers.values()][0];
  let finish;
  setDefer('/api/graph-auto-click',()=>new Promise(resolve=>{finish=resolve;}));
  const preparing=beforeBlur();
  focused=false;w.dispatchEvent(new w.Event('blur'));
  assert.equal(timers.size,0);
  enter();assert.equal(timers.size,0);
  finish({ticket:'stale'});
  await preparing;assert.equal(sends(),1);
  focused=true;
  await beforeBlur();assert.equal(count(),'1 Windows click');
  enter();
  setDefer('/api/graph-auto-click',()=>new Promise(resolve=>{finish=resolve;}));
  const beforeMove=[...timers.values()][0]();
  pointer('pointermove',pad,42,40,{pointerType:'mouse'});
  finish({ticket:'moved'});
  await beforeMove;assert.equal(sends(),1);
  enter();hit=$('graph-canvas');
  await [...timers.values()][0]();assert.equal(timers.size,0);assert.equal(count(),'1 Windows click');
  hit=pad;enter();hidden=true;w.document.dispatchEvent(new w.Event('visibilitychange'));
  assert.equal(timers.size,0);
  hidden=false;enter();w.PySASGraph.update(snapshot,'overview');
  assert.equal(timers.size,0);
  w.PySASGraph.update(snapshot,'graph');enter();$('graph-auto-click-close').click();
  assert.equal(panel.hidden,true);assert.equal(timers.size,0);assert.equal(sends(),1);
});
