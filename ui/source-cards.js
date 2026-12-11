/* Run stream-style source editors, independent of graph execution. */
(function () {
  'use strict';
  const clone=value=>JSON.parse(JSON.stringify(value));
  const E=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const helpers=()=>globalThis.PySASStream.helpers;
  const queue=[];let running=0;
  function pump(){while(running<3&&queue.length){const task=queue.shift();running++;Promise.resolve().then(task.work).then(task.resolve,task.reject).finally(()=>{running--;pump();});}}
  function background(request,data){return new Promise((resolve,reject)=>{queue.push({resolve,reject,work:async()=>{let job=await request('/api/stream-job',data);while(job.status==='WORKING'){await new Promise(done=>setTimeout(done,200));job=await request('/api/stream-job?id='+encodeURIComponent(job.id));}if(job.status!=='READY')throw Error(job.error||'Source preparation failed.');return job.result;}});pump();});}
  function upload(file,requestPath,token,progress){return new Promise((resolve,reject)=>{const xhr=new XMLHttpRequest();xhr.open('POST',requestPath);xhr.setRequestHeader('X-PySAS-Token',token||'');xhr.upload.onprogress=e=>{if(e.lengthComputable)progress(`Uploading ${file.name} · ${Math.round(100*e.loaded/e.total)}%`);};xhr.upload.onload=()=>progress('Reading '+file.name+'…');xhr.onload=()=>{try{const result=JSON.parse(xhr.responseText);if(xhr.status>=200&&xhr.status<300)resolve(result);else reject(Error(result.error||'Upload failed.'));}catch(e){reject(e);}};xhr.onerror=()=>reject(Error('Upload interrupted.'));xhr.send(file);});}
  function analysis(unit){return unit.source_kind==='inline'?unit.analysis:unit.file;}
  function chosen(unit){return unit.sections?.length?unit.sections:unit.section?[unit.section]:[];}
  function unitIssues(unit,info){
    if(info?.source_error)return [info.source_error];
    if(!info||!Number.isInteger(info.lines))return ['Read source to detect sections and line ranges.'];
    if(info&&(info.has_code===false||info.lines===0))return ['The source has no SAS code.'];
    return helpers().selectionErrors(unit,info);
  }
  function rowIssues(row,forRun=false){
    if(row.source_kind==='inline')return row.code.trim()?unitIssues(row,row.analysis):['Enter SAS code.'];
    if(row.source_kind==='egp'){
      const errors=[];
      if(!row.project)errors.push('Choose an EGP.');
      else if(row.project.source_error)errors.push(row.project.source_error);
      if(!row.programs.length)errors.push('Choose one or more EGP programs.');
      for(const program of row.programs)errors.push(...(program.file?unitIssues(program,program.file):[program.source_error||'Source is not loaded.']).map(error=>program.name+': '+error));
      return errors;
    }
    if(!row.file)return ['Choose a SAS file.'];
    return forRun?helpers().selectionErrors(row):unitIssues(row,row.file);
  }
  function summary(row){return row.source_kind==='inline'?row.name||'Inline code':row.source_kind==='egp'?`${row.programs.length} EGP program${row.programs.length===1?'':'s'}`:row.file?.origin_path||row.file?.name||'SAS file needed';}
  const loading=text=>`<span class="stream-loading"><i aria-hidden="true"></i>${E(text)}</span>`;
  function scopeMarkup(unit){
    const info=analysis(unit),sections=info?.sections||[],selected=chosen(unit),missing=selected.filter(name=>!sections.some(s=>s.toLowerCase()===name.toLowerCase()));
    return `<div class="source-scope"><label>Run<select data-unit-field="mode"><option value="whole" ${unit.mode==='whole'?'selected':''}>Whole file</option><option value="lines" ${unit.mode==='lines'?'selected':''}>Between lines</option><option value="section" ${unit.mode==='section'?'selected':''}>Named sections</option></select></label><div class="source-bounds" ${unit.mode==='lines'?'':'hidden'}><label>From line<input type="number" min="1" data-unit-field="row_start" value="${E(unit.row_start??'')}" placeholder="Start"></label><label>To line<input type="number" min="1" data-unit-field="row_end" value="${E(unit.row_end??'')}" placeholder="End"></label></div></div><div class="source-sections" ${unit.mode==='section'?'':'hidden'}>${sections.length?`<fieldset><legend>Selected sections · source order</legend>${sections.map(name=>`<label class="check"><input type="checkbox" data-unit-section="${E(name)}" ${selected.some(s=>s.toLowerCase()===name.toLowerCase())?'checked':''}>${E(name)}</label>`).join('')}</fieldset>`:'<p class="hint">No complete named sections found. Define them with these matching markers:</p><pre class="stream-marker-example">* (please do not delete) section_start: My section;\n/* your SAS code */\n* (please do not delete) section_end: My section;</pre>'}${missing.length?`<p class="inline-error">Unavailable sections: ${E(missing.join(', '))}. <button type="button" class="text-button" data-source-action="clear-sections">Clear</button></p>`:''}${info?.section_issues?.length?`<p class="hint">${E(info.section_issues.join(' '))}</p>`:''}</div>`;
  }
  function create(root,options){
    const views=new Map();let alive=true,dragged=null;
    root.classList.add('source-editor');
    root.innerHTML='<div class="source-list" data-key-list tabindex="0" aria-label="Sources in submission order"></div><button type="button" class="secondary source-add" data-source-action="add">＋ Add file or code</button>';
    const list=root.querySelector('.source-list');
    const rows=()=>options.rows()||[],row=id=>rows().find(item=>item.id===id);
    const view=id=>{if(!views.has(id))views.set(id,{token:0,loading:'',error:'',catalog:null,flow:'',search:'',visible:100});return views.get(id);};
    const node=id=>[...list.querySelectorAll('[data-source-row]')].find(element=>element.dataset.sourceRow===id);
    const unit=id=>{for(const r of rows()){if(r.id===id)return r;const p=r.programs.find(p=>p.id===id);if(p)return p;}return null;};
    const before=key=>options.before?.(key),changed=()=>options.change?.(),signal=()=>options.status?.();
    function busy(){return [...views.values()].some(v=>!!v.loading);}
    function issues(forRun=false){return rows().flatMap((r,i)=>{const v=view(r.id),errors=[...rowIssues(r,forRun)];if(v.error)errors.unshift(v.error);if(v.loading)errors.unshift(v.loading);for(const p of r.programs){const pv=view(p.id);if(pv.error)errors.push(p.name+': '+pv.error);if(pv.loading)errors.unshift(p.name+': '+pv.loading);}return errors.map(error=>`Source ${i+1}: ${error}`);});}
    function focusState(){const e=document.activeElement;if(!root.contains(e))return null;return {row:e.closest('[data-source-row]')?.dataset.sourceRow,unit:e.closest('[data-source-unit]')?.dataset.sourceUnit,field:e.dataset.sourceField||e.dataset.unitField,action:e.dataset.sourceAction,section:e.dataset.unitSection,program:e.dataset.egpProgram,start:e.selectionStart,end:e.selectionEnd};}
    function restoreFocus(state){if(!state)return;let container=node(state.row);if(state.unit)container=[...root.querySelectorAll('[data-source-unit]')].find(e=>e.dataset.sourceUnit===state.unit)||container;const selectors=state.field?`[data-source-field="${state.field}"],[data-unit-field="${state.field}"]`:state.section?'[data-unit-section]':state.program?'[data-egp-program]':`[data-source-action="${state.action}"]`;let target=[...(container?.querySelectorAll(selectors)||[])].find(e=>state.section?e.dataset.unitSection===state.section:state.program?e.dataset.egpProgram===state.program:!e.disabled);target?.focus({preventScroll:true});try{if(state.start!=null)target?.setSelectionRange(state.start,state.end);}catch(_){} }
    function programMarkup(p,index,total){const v=view(p.id);return `<div class="source-program" data-source-unit="${E(p.id)}" data-key-row><div class="source-program-heading"><strong>${index+1}. ${E(p.name)}<small>${E(p.flow)}</small></strong><div><button class="subtle" type="button" data-source-action="program-up" ${index?'':'disabled'} aria-label="Move ${E(p.name)} earlier">↑</button><button class="subtle" type="button" data-source-action="program-down" ${index<total-1?'':'disabled'} aria-label="Move ${E(p.name)} later">↓</button><button class="subtle" type="button" data-source-action="program-remove" aria-label="Remove ${E(p.name)}">×</button></div></div>${v.loading?loading(v.loading):v.error?`<p class="inline-error">${E(v.error)} <button class="text-button" type="button" data-source-action="retry-program">Retry</button></p>`:p.file?scopeMarkup(p):'<p class="hint">Source not loaded.</p>'}</div>`;}
    function choices(r){const v=view(r.id),all=(v.catalog?.programs||[]).filter(p=>(!v.flow||p.flow===v.flow)&&(!v.search||p.name.toLowerCase().includes(v.search.toLowerCase())));return all.slice(0,v.visible).map(p=>`<label class="check"><input type="checkbox" data-egp-program="${E(p.id)}" ${r.programs.some(s=>s.program_id===p.id)?'checked':''} ${p.member?'':'disabled'}><span>${E(p.name)}<small>${E(p.flow)}${p.duplicate?' · '+E(p.id):''}${p.member?'':' · external source; browse the SAS file instead'}</small></span></label>`).join('')+(all.length>v.visible?'<button type="button" class="text-button" data-source-action="more">Show more</button>':'')+(!all.length?'<p class="hint">No matching embedded programs.</p>':'');}
    function catalog(r){const v=view(r.id);if(v.loading)return loading(v.loading);if(!v.catalog)return `<p class="hint">${v.error?E(v.error):'Choose a project to list process flows and programs.'} ${v.error?'<button class="text-button" type="button" data-source-action="read-project">Retry</button>':''}</p>`;return `<div class="source-filters"><label>Process flow<select data-source-field="flow"><option value="">All process flows</option>${[...new Set(v.catalog.programs.map(p=>p.flow))].map(name=>`<option ${name===v.flow?'selected':''}>${E(name)}</option>`).join('')}</select></label><label>Find program<input type="search" data-source-field="search" value="${E(v.search)}"></label></div><div class="source-catalog">${choices(r)}</div>${v.catalog.warnings?.length?`<details><summary>Project notes (${v.catalog.warnings.length})</summary><p class="hint">${v.catalog.warnings.map(E).join('<br>')}</p></details>`:''}`;}
    function fileMarkup(r){
      const file=r.file,path=file?.origin_path;
      const browse=file?`${E(file.name)} · Change…`:options.nativeBrowse()?'Browse SAS file…':'Upload SAS copy…';
      return `<input type="file" accept=".sas" data-source-file hidden>
        <button type="button" class="secondary source-browse" data-source-action="browse">${browse}</button>
        ${path?`<code class="source-original-path" title="${E(path)}">${E(path)}</code>`:''}
        <details class="source-local-path"><summary>${path?'Change linked path':file?'Saved copy · link original file':'Link original file'}</summary>
          <label>Local SAS path<input data-source-field="local_path" value="${E(r.local_path??path??r.legacy_source??'')}" list="stream-local-files" placeholder="Full path to the original .sas file"></label>
          <button type="button" class="secondary" data-source-action="link-file">Link file</button>
        </details>
        ${file?'<button type="button" class="text-button" data-source-action="refresh-source">Refresh source / sections</button>':''}
        ${r.legacy_source&&!file?`<p class="hint">Previous source: ${E(r.legacy_source)}. Browse it to restore this card.</p>`:''}
        ${file&&!file.source_error?`<div data-source-unit="${E(r.id)}">${scopeMarkup(r)}</div>`:''}`;
    }
    function markup(r,index){let content='';if(r.source_kind==='file')content=fileMarkup(r);
      else if(r.source_kind==='inline')content=`<label>Code name<input maxlength="120" data-source-field="name" value="${E(r.name)}" placeholder="Parameters or setup"></label><label>SAS code<textarea rows="4" spellcheck="false" class="stream-code-editor" data-source-field="code" placeholder="%let case_ids = ;">${E(r.code)}</textarea></label><div class="source-inline-scope" data-source-unit="${E(r.id)}" ${r.code.trim()?'':'hidden'}>${r.code.trim()?scopeMarkup(r):''}</div>`;
      else content=`<div class="source-project-buttons"><button type="button" class="secondary" data-source-action="use-connection">Use connection EGP</button><button type="button" class="secondary" data-source-action="browse-project">${options.nativeBrowse()?'Browse EGP…':'Upload EGP copy…'}</button><input type="file" accept=".egp" data-source-project hidden></div><small>${E(r.project?.name||'No project selected')}</small><div class="source-catalog-host">${catalog(r)}</div><div class="source-programs" data-key-list tabindex="0" aria-label="Selected program order">${r.programs.map((p,i)=>programMarkup(p,i,r.programs.length)).join('')}</div>`;
      return `<article class="source-card" data-source-row="${E(r.id)}" data-key-row><div class="source-heading"><span class="source-grip" draggable="true" title="Drag to reorder sources">⠿</span><strong>${index+1}</strong><label><span class="sr-only">Source type ${index+1}</span><select data-source-field="source_kind"><option value="file" ${r.source_kind==='file'?'selected':''}>SAS file</option><option value="inline" ${r.source_kind==='inline'?'selected':''}>Write code</option><option value="egp" ${r.source_kind==='egp'?'selected':''}>EGP programs</option></select></label><div><button type="button" class="subtle" data-source-action="up" ${index?'':'disabled'} aria-label="Move source ${index+1} earlier">↑</button><button type="button" class="subtle" data-source-action="down" ${index<rows().length-1?'':'disabled'} aria-label="Move source ${index+1} later">↓</button><button type="button" class="subtle" data-source-action="remove" aria-label="Remove source ${index+1}">×</button></div></div>${content}<div class="source-status" role="status"></div></article>`;
    }
    function status(){if(!alive)return;for(const r of rows()){const e=node(r.id);if(!e)continue;const v=view(r.id),pending=v.loading||r.programs.some(p=>view(p.id).loading),errors=[v.error,...rowIssues(r),...r.programs.map(p=>view(p.id).error)].filter(Boolean);e.classList.toggle('source-ready',!pending&&!errors.length);e.classList.toggle('source-incomplete',!pending&&!!errors.length);e.setAttribute('aria-busy',String(!!pending));if(r.source_kind==='file')e.querySelector('[data-source-unit]')?.toggleAttribute('hidden',!!pending);e.querySelector('.source-status').innerHTML=pending?loading(v.loading||'Extracting selected programs…'):errors.length?`<span class="stream-incomplete-label">○ ${E(errors[0])}</span>`:'<span class="stream-ready-label">✓ Defined</span>';}signal();}
    function render(key){
      if(!alive)return;
      const saved=focusState(),element=key&&node(key);
      if(element){
        const pathOpen=element.querySelector('.source-local-path')?.open;
        const r=row(key);
        element.outerHTML=markup(r,rows().indexOf(r));
        const details=node(key).querySelector('.source-local-path');
        if(pathOpen&&details)details.open=true;
      }else list.innerHTML=rows().map(markup).join('');
      globalThis.PySASKeys?.refreshLists();status();restoreFocus(saved);
    }
    function optionsFor(u){const element=[...root.querySelectorAll('[data-source-unit]')].find(e=>e.dataset.sourceUnit===u.id);if(!element)return;const saved=focusState();element.innerHTML=scopeMarkup(u);globalThis.PySASKeys?.refreshLists();status();restoreFocus(saved);}
    async function readProject(r){const v=view(r.id),token=++v.token;v.error='';v.loading='Reading process flows…';render(r.id);try{if(!r.project)throw Error('Choose a connection EGP in Graph settings, or browse one here.');const result=await background(options.request,{kind:'project',project:r.project});if(!alive||token!==v.token||!row(r.id))return;v.catalog=result.catalog;v.loading='';render(r.id);}catch(e){if(alive&&token===v.token&&row(r.id)){v.loading='';v.error=e.message;render(r.id);}}}
    async function readProgram(r,p){const v=view(p.id),token=++v.token;v.loading='Extracting code…';v.error='';render(r.id);try{const result=await background(options.request,{kind:'program',project:r.project,program_id:p.program_id});if(!alive||token!==v.token||!row(r.id)?.programs.includes(p))return;before('load-'+p.id);p.file=result.file;delete p.source_error;v.loading='';changed();render(r.id);}catch(e){if(alive&&token===v.token&&row(r.id)?.programs.includes(p)){v.loading='';v.error=e.message;render(r.id);}}}
    async function selectSource(r,project,resolve,label='Choose a file…'){
      const v=view(r.id),token=++v.token;v.loading=label;v.error='';status();
      try{
        const ref=await resolve(text=>{if(alive&&token===v.token){v.loading=text;status();}});
        if(!alive||token!==v.token||row(r.id)!==r)return;
        v.loading='';
        if(!ref){status();return;}
        before('file-'+r.id);
        if(project){r.project=ref;r.programs=[];v.catalog=null;}
        else{r.file=ref;r.local_path=ref.origin_path||'';delete r.legacy_source;}
        changed();render(r.id);
        if(project)readProject(r);
      }catch(e){if(alive&&token===v.token&&row(r.id)===r){v.loading='';v.error=e.message;status();}}
    }
    function chooseFile(r,file,project){
      if(!file)return;
      selectSource(r,project,progress=>{
        if(!(project?/\.egp$/i:/\.sas$/i).test(file.name))throw Error(project?'Choose an EGP file.':'Choose a SAS file.');
        return upload(file,'/api/upload?target=stream&name='+encodeURIComponent(file.name),options.token(),progress);
      },'Reading '+file.name+'…');
    }
    function browse(r,project){
      if(options.nativeBrowse())selectSource(r,project,async()=> (await options.request('/api/task-graph-browse',{suffix:project?'.egp':'.sas'})).file);
      else node(r.id).querySelector(project?'[data-source-project]':'[data-source-file]').click();
    }
    function linkFile(r){
      const path=(r.local_path??r.file?.origin_path??r.legacy_source??'').trim();
      return selectSource(r,false,()=>{
        if(!path)throw Error('Enter a local SAS path first.');
        return options.request('/api/task-graph-source',{path,link:true});
      },'Reading source and sections…');
    }
    async function refreshSource(r){
      const file=r.file;
      if(!file)return;
      const v=view(r.id),token=++v.token;
      v.loading='Reading source and sections…';v.error='';status();
      try{
        const ref=await options.request('/api/task-graph-source',{path:file.origin_path||file.path,name:file.name});
        if(!alive||token!==v.token||row(r.id)!==r)return;
        r.file=ref;
      }catch(e){
        if(!alive||token!==v.token||row(r.id)!==r)return;
        r.file={...file,source_error:e.message};
      }
      v.loading='';render(r.id);
    }
    function refreshFiles(){
      for(const r of rows())if(r.source_kind==='file'&&r.file&&!view(r.id).loading)refreshSource(r);
    }
    function analyze(r){const v=view(r.id),token=++v.token;clearTimeout(v.timer);v.error='';v.loading=r.code.trim()?'Reading sections…':'';status();if(!r.code.trim()){r.analysis=null;const e=node(r.id)?.querySelector('.source-inline-scope');if(e)e.hidden=true;return;}v.timer=setTimeout(async()=>{try{const result=await options.request('/api/stream-analyze',{code:r.code});if(!alive||token!==v.token||!row(r.id))return;r.analysis=result;v.loading='';const e=node(r.id)?.querySelector('.source-inline-scope');if(e){e.hidden=false;optionsFor(r);}status();}catch(e){if(alive&&token===v.token&&row(r.id)){v.loading='';v.error=e.message;status();}}},300);}
    function onField(event){const e=event.target,r=row(e.closest('[data-source-row]')?.dataset.sourceRow);if(!r)return;
      if(e.hasAttribute('data-source-file')||e.hasAttribute('data-source-project')){chooseFile(r,e.files[0],e.hasAttribute('data-source-project'));e.value='';return;}
      if(e.dataset.egpProgram){const exists=r.programs.find(p=>p.program_id===e.dataset.egpProgram);before('programs-'+r.id);if(!e.checked){r.programs=r.programs.filter(p=>p!==exists);if(exists)view(exists.id).token++;changed();render(r.id);}else if(!exists){const selected=view(r.id).catalog.programs.find(p=>p.id===e.dataset.egpProgram),p={...helpers().row(),program_id:selected.id,name:selected.name,flow:selected.flow};r.programs.push(p);changed();readProgram(r,p);}return;}
      const u=unit(e.closest('[data-source-unit]')?.dataset.sourceUnit)||r;
      if(e.dataset.unitSection){before('scope-'+u.id);const names=analysis(u)?.sections||[],chosenSet=new Set(chosen(u).map(s=>s.toLowerCase()));if(e.checked)chosenSet.add(e.dataset.unitSection.toLowerCase());else chosenSet.delete(e.dataset.unitSection.toLowerCase());u.sections=names.filter(s=>chosenSet.has(s.toLowerCase()));u.section='';changed();status();return;}
      if(e.dataset.unitField){const key=e.dataset.unitField;before('scope-'+u.id);u[key]=key.startsWith('row_')?(e.value===''?null:Number(e.value)):e.value;changed();if(key==='mode')optionsFor(u);else status();return;}
      const key=e.dataset.sourceField;if(!key)return;
      if(key==='local_path'){r.local_path=e.value;return;}
      if(key==='flow'||key==='search'){view(r.id)[key]=e.value;view(r.id).visible=100;node(r.id).querySelector('.source-catalog').innerHTML=choices(r);return;}
      before('source-'+r.id+'-'+key);r[key]=e.value;changed();
      if(key==='source_kind'){const v=view(r.id);v.token++;clearTimeout(v.timer);v.loading='';v.error='';render(r.id);if(r.source_kind==='egp'){if(!r.project)r.project=clone(options.connection()||null);readProject(r);}else if(r.source_kind==='inline'&&r.code.trim())analyze(r);}
      else if(key==='code')analyze(r);else status();
    }
    root.addEventListener('change',onField);
    root.addEventListener('input',event=>{const e=event.target;if(['code','name','search','local_path'].includes(e.dataset.sourceField)||e.dataset.unitField?.startsWith('row_'))onField(event);});
    root.addEventListener('click',event=>{const button=event.target.closest('[data-source-action]');if(!button||button.disabled)return;const action=button.dataset.sourceAction;
      if(action==='add'){before('add-source');rows().push(helpers().row());changed();render();list.lastElementChild?.querySelector('[data-source-action="browse"]').focus();return;}
      const r=row(button.closest('[data-source-row]')?.dataset.sourceRow);if(!r)return;
      if(action==='browse'){browse(r,false);return;}
      if(action==='link-file'){linkFile(r);return;}
      if(action==='refresh-source'){refreshSource(r);return;}
      if(action==='browse-project'){browse(r,true);return;}
      if(action==='read-project'){readProject(r);return;}
      if(action==='more'){view(r.id).visible+=100;node(r.id).querySelector('.source-catalog').innerHTML=choices(r);return;}
      if(action==='use-connection'){before('project-'+r.id);r.project=clone(options.connection()||null);r.programs=[];changed();readProject(r);return;}
      const u=unit(button.closest('[data-source-unit]')?.dataset.sourceUnit)||r;
      if(action==='retry-program'){readProgram(r,u);return;}
      before(action+'-'+r.id);
      if(action==='clear-sections'){const available=analysis(u)?.sections||[];u.sections=chosen(u).filter(s=>available.some(name=>s.toLowerCase()===name.toLowerCase()));u.section='';changed();optionsFor(u);return;}
      if(action.startsWith('program-')){const index=r.programs.indexOf(u);if(action==='program-remove'){r.programs.splice(index,1);view(u.id).token++;}else{const next=index+(action==='program-up'?-1:1);[r.programs[index],r.programs[next]]=[r.programs[next],r.programs[index]];}changed();render(r.id);return;}
      const index=rows().indexOf(r);if(action==='remove'){rows().splice(index,1);view(r.id).token++;clearTimeout(view(r.id).timer);for(const p of r.programs)view(p.id).token++;}else{const next=index+(action==='up'?-1:1);[rows()[index],rows()[next]]=[rows()[next],rows()[index]];}changed();render();if(action==='remove')root.querySelector('.source-add').focus();
    });
    root.addEventListener('dragstart',event=>{if(!event.target.closest('.source-grip'))return;dragged=event.target.closest('[data-source-row]').dataset.sourceRow;event.dataTransfer?.setData('text/plain',dragged);if(event.dataTransfer)event.dataTransfer.effectAllowed='move';});
    root.addEventListener('dragover',event=>{if(!dragged)return;const target=event.target.closest('[data-source-row]');if(!target)return;event.preventDefault();for(const e of list.children)e.classList.remove('source-drop-before','source-drop-after');const rect=target.getBoundingClientRect();target.classList.add(event.clientY>rect.top+rect.height/2?'source-drop-after':'source-drop-before');});
    root.addEventListener('drop',event=>{const target=event.target.closest('[data-source-row]');if(!dragged||!target)return;event.preventDefault();const from=row(dragged),to=row(target.dataset.sourceRow);if(from&&to&&from!==to){before('reorder-sources');rows().splice(rows().indexOf(from),1);rows().splice(rows().indexOf(to)+(target.classList.contains('source-drop-after')?1:0),0,from);changed();}dragged=null;render();});
    root.addEventListener('dragend',()=>{dragged=null;for(const e of list.children)e.classList.remove('source-drop-before','source-drop-after');});
    render();for(const r of rows()){if(r.source_kind==='egp'&&r.project){readProject(r);for(const p of r.programs)if(!Number.isInteger(p.file?.lines))readProgram(r,p);}if(r.source_kind==='inline'&&r.code.trim()&&!r.analysis)analyze(r);if(r.source_kind==='file'&&r.file&&(!Number.isInteger(r.file.lines)||r.file.source_error))refreshSource(r);}
    return {root,render,issues,busy,refreshFiles,destroy(){alive=false;for(const v of views.values())clearTimeout(v.timer);views.clear();}};
  }
  globalThis.PySASSourceCards={create,background,upload,rowIssues,summary,scope:unit=>helpers().scope(unit)};
})();
