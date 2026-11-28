(() => {
  'use strict';
  const MAX_BODY_CHARS = 16777216;
  const MAX_AGENTS = 400;
  const MAX_AGENT_BYTES = 32768;
  const encoder=new TextEncoder(), decoder=new TextDecoder('utf-8',{fatal:true});
  const $=id=>document.getElementById(id), renderer=window.agentWorkflow, root=$('agent-workflow');
  const object=value=>value!==null && typeof value==='object' && !Array.isArray(value);
  const token=/^[a-z][a-z0-9-]{0,31}$/;
  const resolutions=new Set(['explicit-marker','reference-binding','none','invalid-marker','ambiguous-marker','unresolved-marker']);
  const workflowRef=/^[A-Za-z][A-Za-z0-9-]{0,31}(?:@[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})?\/[A-Za-z][A-Za-z0-9-]{0,31}$/;
  const statuses=new Set(['ongoing','blocked','failed','finished','unknown']);
  const progressStates=new Set(Object.keys(renderer.states));
  const runImpacts=new Set(JSON.parse(document.getElementById('workflow-options').textContent).runImpacts);
  const diagnosticCodes=new Set(['plan-unreadable','invalid-marker','ambiguous-marker','missing-target','unknown-node','unknown-status','conflicting-status']);
  const clean=(value,limit=200)=>typeof value==='string'?value.replace(/[\u0000-\u001f\u007f-\u009f\ud800-\udfff\u2028\u2029]/gu,' ').slice(0,limit):'';
  function validRawID(value) {
    return typeof value==='string' && [...value].length>0 && [...value].length<=200 && !/[\u0000-\u001f\u007f-\u009f\ud800-\udfff\u2028\u2029]/u.test(value);
  }
  function validIdentity(value) {
    if(typeof value!=='string' || value.length>442 || [...value].length>242)return false;
    const first=value.indexOf(':'),second=value.indexOf(':',first+1);
    return first>0 && second>first && token.test(value.slice(0,first)) && ['thread','subagent'].includes(value.slice(first+1,second)) && validRawID(value.slice(second+1));
  }
  class MonitorError extends Error {}
  function normalizeState(value) {
    if(!object(value) || value.schemaVersion!==2 || typeof value.catalogRevision!=='string' || !object(value.connection) || !object(value.source) || !Array.isArray(value.agents) || value.agents.length>MAX_AGENTS)throw new MonitorError('Unsupported monitor response');
    if(!['connected','stale','unavailable'].includes(value.connection.status))throw new MonitorError('Invalid connection state');
    const seen=new Set();
    for(const agent of value.agents) {
      if(!object(agent) || !validIdentity(agent.id) || seen.has(agent.id) || (agent.parentId!==null && !validIdentity(agent.parentId)) || !['root','fork','subagent'].includes(agent.lineageKind) || agent.runtimeRole!==null || !statuses.has(agent.status) || (agent.executionState!==undefined && !progressStates.has(agent.executionState)) || (agent.projectId!==null && !validRawID(agent.projectId)) || (agent.runId!==null && !validRawID(agent.runId)) || !['absent','inspected','unreadable'].includes(agent.planAvailability) || (agent.runImpact!==null && !runImpacts.has(agent.runImpact)))throw new MonitorError('Invalid agent identity or observation');
      if(agent.createdAt!=null && (typeof agent.createdAt!=='string' || agent.createdAt.length>64))throw new MonitorError('Invalid creation timestamp');
      if(!object(agent.workflow) || !resolutions.has(agent.workflow.resolution) || !object(agent.reportedProgress) || Object.keys(agent.reportedProgress).length>256 || !Array.isArray(agent.diagnostics) || agent.diagnostics.length>4 || !Array.isArray(agent.taskPlan) || agent.taskPlan.length>25 || typeof agent.previewTruncated!=='boolean')throw new MonitorError('Invalid workflow evidence');
      for(const field of ['requestedRef','resolvedRef'])if(agent.workflow[field]!==null && (typeof agent.workflow[field]!=='string' || agent.workflow[field].length>83 || !workflowRef.test(agent.workflow[field])))throw new MonitorError('Invalid workflow reference');
      if(['none','invalid-marker','ambiguous-marker','unresolved-marker'].includes(agent.workflow.resolution) && agent.workflow.resolvedRef!==null)throw new MonitorError('Invalid workflow resolution');
      if(agent.workflow.resolution!=='explicit-marker' && Object.keys(agent.reportedProgress).length)throw new MonitorError('Progress requires explicit markers');
      for(const [id,status] of Object.entries(agent.reportedProgress))if(!token.test(id) || !progressStates.has(status))throw new MonitorError('Invalid reported progress');
      for(const diagnostic of agent.diagnostics)if(!object(diagnostic) || !diagnosticCodes.has(diagnostic.code) || Object.entries(diagnostic).some(([key,arg])=>!['code','ref','node'].includes(key) || typeof arg!=='string' || arg.length>83 || !/^[A-Za-z0-9@./-]+$/.test(arg)))throw new MonitorError('Invalid workflow diagnostic');
      for(const step of agent.taskPlan)if(!object(step) || typeof step.text!=='string' || [...step.text].length>240 || typeof step.status!=='string' || step.status.length>32)throw new MonitorError('Invalid plan preview');
      if(encoder.encode(JSON.stringify(agent)).length>MAX_AGENT_BYTES)throw new MonitorError('Agent record is too large');
      seen.add(agent.id);
    }
    return value;
  }
  function el(tag,text,cls) {const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
  function button(text,action,key) {const node=el('button',text);node.type='button';node.addEventListener('click',action);if(key)node.dataset.focusKey=key;return node;}
  function replace(host,children) {
    const focus=document.activeElement, key=host.contains(focus)?focus.dataset.focusKey:null;
    const scrollTop=host.scrollTop;
    host.replaceChildren(...children);
    host.scrollTop=scrollTop;
    if(key)for(const candidate of host.querySelectorAll('[data-focus-key]'))if(candidate.dataset.focusKey===key){candidate.focus({preventScroll:true});break;}
  }
  let data=null, selected=null, error=null, catalogChanged=false;
  const groupOpen={working:true,settled:false};
  let renderedAgent=null, renderedRun=null, lastExplicit=null, held=null, applying=false, referenceOverride=false, detailNode=null;
  const expanded=new Set(), signatures=new Map();
  function changed(key,value) {const signature=JSON.stringify(value);if(signatures.get(key)===signature)return false;signatures.set(key,signature);return true;}
  function agentsByID(){return new Map((data?.agents || []).map(agent=>[agent.id,agent]));}
  function createdTime(agent){const time=typeof agent.createdAt==='string'?Date.parse(agent.createdAt):NaN;return Number.isFinite(time)?time:-Infinity;}
  const newestFirst=(a,b)=>(createdTime(b)-createdTime(a)) || (a.id<b.id?-1:a.id>b.id?1:0);
  function children(id){return (data?.agents || []).filter(agent=>agent.parentId===id).sort(newestFirst);}
  function rootOf(agent,byID=agentsByID()) {
    const seen=new Set();
    while(agent?.parentId && byID.has(agent.parentId) && !seen.has(agent.id)){seen.add(agent.id);agent=byID.get(agent.parentId);}
    return agent;
  }
  const working=agent=>['ongoing','blocked'].includes(agent.status);
  function selectionPath(byID=agentsByID()) {
    const path=[];let agent=byID.get(selected);
    for(let depth=0;agent && depth<32 && !path.includes(agent.id);depth++){path.push(agent.id);agent=byID.get(agent.parentId);}
    return path;
  }
  function canSelect(agent) {return !agent.parentId || selectionPath().includes(agent.parentId);}
  function choose(id) {
    const next=agentsByID().get(id);if(!next || !canSelect(next))return false;
    if(selected!==id){held=null;lastExplicit=null;renderedAgent=null;renderedRun=null;referenceOverride=false;}
    selected=id;
    for(let item=agentsByID().get(id),depth=0;item?.parentId && depth<32;depth++){expanded.add(item.parentId);item=agentsByID().get(item.parentId);}
    $('agent-facts').open=false;render();setAgentsOpen(false);
  }
  function setAgentsOpen(open) {
    document.body.classList.toggle('agents-open',open);$('show-agents').setAttribute('aria-expanded',String(open));
    if(open)$('close-agents').focus();
  }
  function renderSidebar() {
    const agents=data?.agents || [],byID=agentsByID(), roots=agents.filter(agent=>!agent.parentId || !byID.has(agent.parentId)).sort(newestFirst);
    $('agent-count').textContent=`${roots.length} families · ${agents.length} agents`;
    $('partial-warning').hidden=!data?.source.truncated;
    if(!changed('sidebar',[agents.map(a=>[a.id,a.parentId,a.title,a.createdAt,a.status,a.executionState,a.project,a.providerLabel,a.model,a.workflow]),selected,groupOpen,[...expanded]]))return;
    function row(agent,depth=0,seen=new Set()) {
      const box=el('div',undefined,depth?'nested':'family'),line=el('div',undefined,'family-row');
      if(seen.has(agent.id) || depth>32)return box;
      const nextSeen=new Set(seen);nextSeen.add(agent.id);
      const descendants=children(agent.id);
      const state=agent.executionState || agent.status;
      const item=button('',()=>choose(agent.id),'agent:'+agent.id);item.className='agent-row state-tone';item.dataset.state=state;item.dataset.agentId=agent.id;item.setAttribute('aria-current',String(selected===agent.id));
      item.disabled=!canSelect(agent);if(item.disabled)item.title='Select the parent before this child';
      const meta=el('span',undefined,'agent-meta'),project=el('span',clean(agent.project,80),'agent-project');
      meta.append(project,renderer.stateBadge(state));item.append(meta,el('span',clean(agent.title),'agent-name'));
      item.append(el('small',[clean(agent.providerLabel,80),descendants.length?descendants.length+' children':clean(agent.model,80),agent.status==='ongoing' && state==='finished'?'active work':''].filter(Boolean).join(' · ')));
      const list=el('div',undefined,'family-children');list.id='children:'+agent.id;list.hidden=!expanded.has(agent.id);list.setAttribute('role','group');list.setAttribute('aria-label','Children of '+clean(agent.title));
      if(descendants.length){
        const open=expanded.has(agent.id),toggle=button('',()=>{if(expanded.has(agent.id))expanded.delete(agent.id);else expanded.add(agent.id);renderSidebar();},'expand:'+agent.id);
        toggle.className='family-toggle';toggle.setAttribute('aria-label',(open?'Hide':'Show')+' '+descendants.length+' children of '+clean(agent.title));toggle.setAttribute('aria-expanded',String(open));toggle.setAttribute('aria-controls',list.id);
        const arrow=el('span','›');arrow.setAttribute('aria-hidden','true');toggle.append(arrow);line.append(toggle);
      }
      item.title=clean(agent.title)+(item.disabled?' · Select the parent before this child':'');line.append(item);box.append(line);
      if(descendants.length){if(expanded.has(agent.id))for(const child of descendants)list.append(row(child,depth+1,nextSeen));box.append(list);}return box;
    }
    const scrollTop=$('agent-list').scrollTop;
    for(const name of ['working','settled']){
      const matching=roots.filter(agent=>working(agent)===(name==='working')),host=$(name+'-families');
      $('group-'+name).setAttribute('aria-expanded',String(groupOpen[name]));$(name+'-count').textContent=String(matching.length);host.hidden=!groupOpen[name];
      replace(host,groupOpen[name]?(matching.length?matching.map(agent=>row(agent)):[el('p','No '+name+' families.','agent-empty')]):[]);
    }
    $('agent-list').scrollTop=scrollTop;
  }
  function agentLink(agent,prefix='') {return button(prefix+clean(agent.title),()=>choose(agent.id),'link:'+prefix+agent.id);}
  function renderDetailChildren() {
    $('detail-children')?.remove();
    const selectedAgent=agentsByID().get(selected),entry=renderer.resolve(renderer.selection);
    const node=entry?.workflow.nodes.find(item=>item.id===detailNode);
    if(!selectedAgent || !node?.delegation)return;
    // Delegation targets are pack data. Match the child's resolved workflow,
    // never a Firstpick node, a title, or a provider name.
    const targets=new Set(node.delegation.referenceIds.map(id=>entry.workflow.references?.find(ref=>ref.id===id)).filter(Boolean).map(ref=>{
      const pack=ref.packId || entry.pack.id, version=ref.version || (pack===entry.pack.id?entry.pack.version:catalog.activeVersions[pack]);
      return renderer.resolve(`${pack}@${version}/${ref.workflowId}`)?.key;
    }));
    const matching=children(selected).filter(child=>targets.has(child.workflow.resolvedRef));
    if(!matching.length)return;
    const box=el('section',undefined,'detail-children');box.id='detail-children';
    box.append(button('Show '+matching.length+' children in sidebar',()=>{
      for(const id of selectionPath())expanded.add(id);
      const selectedRoot=rootOf(selectedAgent);groupOpen[working(selectedRoot)?'working':'settled']=true;renderSidebar();
      if(matchMedia('(max-width:760px)').matches){renderer.close();setAgentsOpen(true);}
      for(const item of $('agent-list').querySelectorAll('.agent-row'))if(item.dataset.agentId===matching[0].id){item.focus();break;}
    }));$('detail-content').append(box);renderer.reposition();
  }
  function renderTrackingNotice(agent) {
    const reasons=[];
    const connection=error?(data?.connection.lastSuccessAt && data?.connection.status!=='unavailable'?'stale':'unavailable'):data?.connection.status;
    if(connection==='stale')reasons.push('The monitor connection is stale; displayed reports may be out of date.');
    if(connection==='unavailable')reasons.push('The runtime data source is unavailable.');
    if(!agent) {
      if(!reasons.length)reasons.push(data?'No agent is available to track.':'Waiting for runtime data.');
    } else if(catalogChanged)reasons.push('The workflow catalog changed. Reload this page to resume tracking.');
    else if(referenceOverride)reasons.push('You are viewing reference guidance; live step highlighting is paused. Follow the selected agent to return to tracking.');
    else if(agent.planAvailability==='unreadable')reasons.push('The current-run plan cannot be read; its format is invalid or exceeds monitor limits.');
    else if(!agent.runId)reasons.push('No execution run is recorded for this agent.');
    else {
      const resolution=agent.workflow.resolution;
      const resolutionReasons={
        'invalid-marker':'A workflow marker is malformed. Correct its format in the structured plan.',
        'ambiguous-marker':'Workflow markers identify conflicting targets or multiple markers occur in one plan step. Use one workflow and one marker per step.',
        'unresolved-marker':'The requested workflow or version is unavailable in the loaded catalog.',
      };
      if(resolutionReasons[resolution])reasons.push(resolutionReasons[resolution]);
      else if(resolution!=='explicit-marker') {
        if(agent.planAvailability==='absent')reasons.push('No structured plan reported for this run.');
        else if(!agent.taskPlan.length && !agent.previewTruncated)reasons.push('The structured plan is empty.');
        else reasons.push('Plan has no workflow markers.');
        if(resolution==='none')reasons.push('No workflow is assigned or configured.');
        reasons.push('The monitor cannot determine whether this workflow is being followed.');
      } else {
        for(const diagnostic of agent.diagnostics) {
          if(diagnostic.code==='unknown-node')reasons.push('Unknown step ID: '+clean(diagnostic.node,32)+'. Its marker does not match a step in this workflow.');
          if(diagnostic.code==='unknown-status')reasons.push('A reported step status is unsupported. Update the structured plan with a supported status.');
          if(diagnostic.code==='conflicting-status')reasons.push('Conflicting statuses for step: '+clean(diagnostic.node,32)+'. Report one status per step.');
        }
        const entry=renderer.resolve(agent.workflow.resolvedRef);
        if(!entry)reasons.push('The reported workflow is unavailable in this page’s catalog. Reload this page.');
        else {
          const missing=entry.workflow.nodes.filter(node=>node.kind==='step' && !Object.hasOwn(agent.reportedProgress,node.id)).length;
          if(missing)reasons.push(missing+' diagram '+(missing===1?'step has':'steps have')+' no progress report. Unreported steps may be unused branches; their reason cannot be determined.');
        }
        if(!Object.keys(agent.reportedProgress).length && !reasons.length)reasons.push('No usable step reports were found in the current-run plan.');
      }
    }
    const notice=$('workflow-tracking-notice');
    const partial=agent && !catalogChanged && !referenceOverride && agent.workflow.resolution==='explicit-marker' && Object.values(agent.reportedProgress).some(state=>state!=='unknown');
    notice.hidden=!reasons.length;
    const prefix=connection==='stale'?'Workflow tracking is not current: ':partial?'Workflow is partially tracked: ':'Workflow is not tracked: ';
    notice.textContent=reasons.length?prefix+reasons.join(' '):'';
  }
  function renderSelected() {
    const agent=agentsByID().get(selected);
    if(!agent){
      renderer.select(null,'No agent selected');renderer.setEvidence({});
      $('agent-title').textContent='No agents available';$('agent-summary').textContent='';
      $('agent-state').replaceChildren();$('agent-state').hidden=true;
      $('agent-reason').hidden=true;$('agent-reason').textContent='';$('workflow-evidence').textContent='No agent selected';
      for(const id of ['agent-breadcrumb','current-positions','agent-facts-list','task-plan'])$(id).replaceChildren();
      for(const key of ['positions','breadcrumb','facts','detail-children'])signatures.delete(key);
      $('agent-facts').open=false;$('plan-preview-notice').hidden=true;
      renderedAgent=renderedRun=lastExplicit=held=null;renderTrackingNotice(null);return;
    }
    $('agent-title').textContent=clean(agent.title);$('agent-summary').textContent=[clean(agent.project,80),clean(agent.providerLabel,80),clean(agent.model,80),clean(agent.activity,200)].filter(Boolean).join(' · ');
    $('agent-state').replaceChildren(renderer.stateBadge(agent.executionState || agent.status));$('agent-state').hidden=false;
    $('agent-reason').hidden=!agent.reason;$('agent-reason').textContent=clean(agent.reason);
    const sameAgent=renderedAgent===agent.id, newRun=sameAgent && renderedRun!==agent.runId;
    const resolution=agent.workflow.resolution;
    if(!sameAgent){held=null;lastExplicit=null;}
    if(newRun){held=lastExplicit || held;lastExplicit=null;referenceOverride=false;}
    const eligible=['absent','inspected'].includes(agent.planAvailability) && ['reference-binding','none'].includes(resolution);
    if(!eligible || catalogChanged)held=null;
    if(!eligible && resolution!=='explicit-marker')lastExplicit=null;
    if(resolution==='explicit-marker')lastExplicit=agent.workflow.resolvedRef;
    if(held && !renderer.resolve(held))held=null;
    let reference=eligible && held?held:agent.workflow.resolvedRef;
    const descriptions={'explicit-marker':'Current-run structured plan markers','reference-binding':'Configured reference guide. No recorded workflow position.','invalid-marker':'Invalid workflow marker. No diagram selected.','ambiguous-marker':'Conflicting workflow markers. No diagram selected.','unresolved-marker':'Requested workflow is unavailable. No diagram selected.','none':'No workflow evidence or reference binding.'};
    let evidence=agent.planAvailability==='unreadable'?'Current-run plan is unreadable. No diagram or colors shown.':held?'Waiting for current-run markers. Open guidance remains available.':descriptions[resolution];
    if(catalogChanged){reference=null;evidence='Workflow catalog changed. Reload this page before displaying workflow evidence.';}
    if(referenceOverride && !catalogChanged){reference=renderer.selection;evidence='Reference guidance. Follow the selected agent to return to live evidence.';}
    applying=true;renderer.select(reference,evidence);applying=false;
    const showEvidence=!catalogChanged && !held && reference===agent.workflow.resolvedRef && resolution==='explicit-marker';
    renderer.setEvidence(showEvidence?agent.reportedProgress:{},showEvidence?agent.runImpact:null);
    $('workflow-evidence').textContent=evidence;
    if(eligible && !catalogChanged && !referenceOverride) {
      const notice=agent.planAvailability==='absent'?'No structured plan reported for this run.':'Plan has no workflow markers.';
      $('workflow-evidence').append(document.createTextNode(' '+notice));
      const reportingEntry=renderer.resolve(agent.workflow.resolvedRef);
      const example=reportingEntry?.workflow.nodes.find(node=>node.kind==='step');
      if(example) $('workflow-evidence').append(document.createTextNode(' To enable colors, report each step through the structured plan tool with its workflow marker, for example '),el('code',`[workflow:${reportingEntry.key}/${example.id}]`),document.createTextNode('.'));
    }
    if(referenceOverride){const follow=button('Follow selected agent',()=>{referenceOverride=false;renderSelected();});$('workflow-evidence').append(document.createTextNode(' '),follow);}
    const entry=renderer.resolve(reference);
    const positions=showEvidence?(entry?.workflow.nodes || []).filter(node=>['queued','ongoing','waiting','blocked','failed','interrupted'].includes(agent.reportedProgress[node.id])):[];
    if(changed('positions',[agent.id,positions.map(node=>[node.id,node.label]),showEvidence]))replace($('current-positions'),positions.map(node=>button('Locate '+node.label,()=>renderer.locate(node.id),'locate:'+node.id)));
    const byID=agentsByID(), ancestry=[];let cursor=agent;
    for(let depth=0;cursor && depth<32 && !ancestry.includes(cursor);depth++){ancestry.unshift(cursor);cursor=byID.get(cursor.parentId);}
    if(changed('breadcrumb',ancestry.map(a=>[a.id,a.title])))replace($('agent-breadcrumb'),ancestry.slice(0,-1).map(item=>agentLink(item,'← ')));
    const descendants=children(selected);
    if(changed('facts',[agent,catalogChanged])) {
      const resolvedEntry=catalogChanged?null:renderer.resolve(agent.workflow.resolvedRef);
      const facts=[['Provider',clean(agent.providerLabel,80)],['Model',clean(agent.model,80)],['Workflow',resolvedEntry?.workflow.title || 'Unavailable'],['Runtime role','Unknown'],['Lifecycle',clean(agent.runtimeStatus,32)],['Plan',agent.planAvailability],['Source',agent.id.slice(0,agent.id.indexOf(':'))],['Project ID',agent.projectId || 'None'],['Run ID',agent.runId || 'None'],['Evidence',resolution],['Diagnostics',agent.diagnostics.map(d=>[d.code,d.node || d.ref].filter(Boolean).join(' · ')).join('; ') || 'None']];
      replace($('agent-facts-list'),facts.flatMap(([label,value])=>[el('dt',label),el('dd',value)]));
      replace($('task-plan'),agent.taskPlan.map(step=>el('li',clean(step.text,480)+' · '+clean(step.status,32))));
      $('plan-preview-notice').hidden=!agent.previewTruncated;
    }
    if(changed('detail-children',[selected,renderer.selection,detailNode,descendants.map(a=>[a.id,a.title,a.workflow])]))renderDetailChildren();
    renderTrackingNotice(agent);
    renderedAgent=agent.id;renderedRun=agent.runId;
  }
  function render() {
    const lastSuccess=clean(data?.connection.lastSuccessAt,40);
    const retainedSuccess=lastSuccess && data?.connection.status!=='unavailable';
    const connection=error?(retainedSuccess?'stale':'unavailable'):data?.connection.status || 'connecting';
    const sampleTime=lastSuccess?'Last success '+lastSuccess:'';
    $('connection-status').textContent=({connected:'Live',stale:'Stale',unavailable:'Unavailable',connecting:'Connecting'})[connection]+(connection==='stale' && sampleTime?' · '+sampleTime:'')+(error?' · '+error:'');
    $('connection-status').title=[clean(error || data?.connection.error || ''),sampleTime].filter(Boolean).join(' · ');
    renderSidebar();renderSelected();
  }
  function applySnapshot(snapshot) {
    const previousPath=selectionPath();
    data=snapshot;error=null;catalogChanged=snapshot.catalogRevision!==renderer.catalogRevision;
    const byID=agentsByID();
    if(!byID.has(selected)){
      const roots=snapshot.agents.filter(agent=>!agent.parentId || !byID.has(agent.parentId)).sort(newestFirst);
      selected=previousPath.find(id=>byID.has(id)) || (roots.find(working) || roots[0])?.id || null;renderedAgent=null;held=null;lastExplicit=null;referenceOverride=false;
    }
    render();
  }
  for(const name of ['working','settled'])$('group-'+name).addEventListener('click',()=>{groupOpen[name]=!groupOpen[name];renderSidebar();});
  $('show-agents').addEventListener('click',()=>setAgentsOpen(true));$('close-agents').addEventListener('click',()=>{setAgentsOpen(false);$('show-agents').focus();});
  document.addEventListener('keydown',event=>{if(event.key==='Escape' && document.body.classList.contains('agents-open')){setAgentsOpen(false);$('show-agents').focus();}});
  root.addEventListener('workflow:changed',()=>{if(!applying){referenceOverride=true;renderer.setEvidence({});held=null;renderSelected();}});
  root.addEventListener('workflow:detail',event=>{detailNode=event.detail.nodeId;renderDetailChildren();});
  root.addEventListener('workflow:closed',()=>{detailNode=null;});
  async function fetchJSON(url) {
    const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),8000);
    try {
      const response=await fetch(url,{cache:'no-store',credentials:'same-origin',headers:{Accept:'application/json'},signal:abort.signal});
      if(!response.ok)throw new MonitorError('Monitor returned HTTP '+response.status);
      if(!(response.headers.get('content-type') || '').includes('application/json'))throw new MonitorError('Monitor returned a non-JSON response');
      const reader=response.body.getReader(),parts=[];let size=0;
      try {while(true){const {value,done}=await reader.read();if(done)break;size+=value.byteLength;if(size>MAX_BODY_CHARS){await reader.cancel();throw new MonitorError('Monitor response is too large');}parts.push(value);}}finally{reader.releaseLock();}
      const bytes=new Uint8Array(size);let offset=0;for(const part of parts){bytes.set(part,offset);offset+=part.length;}
      return JSON.parse(decoder.decode(bytes));
    } catch(failure) {
      if(failure instanceof MonitorError)throw failure;
      throw new MonitorError(failure?.name==='AbortError'?'Monitor request timed out':'Monitor response unavailable');
    } finally {clearTimeout(timer);}
  }
  const themeVariables={canvas:['--background'],accent:['--chart-1'],surface:['--card'],surfaceOverlay:['--popover'],border:['--border'],secondary:['--secondary'],focus:['--ring'],foreground:['--foreground'],mutedForeground:['--muted-foreground'],chrome:['--wf-chrome'],sidebarRowHover:['--wf-row-hover'],sidebarRowActive:['--wf-row-active'],sidebarRowSelected:['--wf-row-selected'],sidebarBorder:['--wf-sidebar-border']};
  const appliedVariables=new Set();let themeSignature=null;
  function applyTheme(theme) {
    if(JSON.stringify(theme)===themeSignature)return;themeSignature=JSON.stringify(theme);
    const colors=object(theme?.colors)?theme.colors:{}, next=new Map(),style=document.documentElement.style;
    for(const [key,variables] of Object.entries(themeVariables)){const value=colors[key] || (key==='surfaceOverlay'?colors.surfaceRaised:null);if(typeof value==='string' && /^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(value))for(const variable of variables)next.set(variable,value);}
    for(const variable of appliedVariables)if(!next.has(variable))style.removeProperty(variable);
    appliedVariables.clear();for(const [variable,value] of next){style.setProperty(variable,value);appliedVariables.add(variable);}
    style.removeProperty('--wf-backdrop');
    document.documentElement.dataset.appearance=theme?.appearance==='light'?'light':'dark';
  }
  let stateTimer=0,themeTimer=0,statePolling=false,themePolling=false,failures=0,disposed=false;
  async function pollState() {
    if(statePolling || document.hidden || disposed)return;statePolling=true;stateTimer=0;let delay=2000;
    try {const value=normalizeState(await fetchJSON('/api/state'));applySnapshot(value);failures=0;delay=Math.min(30000,Math.max(500,Number(value.connection.refreshMs)||2000));}
    catch(failure){failures++;error=failure instanceof MonitorError?failure.message:'Monitor update failed';delay=Math.min(16000,2000*2**Math.min(failures-1,3));render();}
    finally{statePolling=false;if(!document.hidden && !disposed)stateTimer=setTimeout(pollState,delay);}
  }
  async function pollTheme() {
    if(themePolling || document.hidden || disposed)return;themePolling=true;themeTimer=0;
    try {applyTheme(await fetchJSON('/api/theme'));}catch {/* Keep the last successfully applied theme during disconnection. */}
    finally{themePolling=false;if(!document.hidden && !disposed)themeTimer=setTimeout(pollTheme,30000);}
  }
  document.addEventListener('visibilitychange',()=>{clearTimeout(stateTimer);clearTimeout(themeTimer);stateTimer=themeTimer=0;if(!document.hidden){pollState();pollTheme();}});
  window.addEventListener('pagehide',()=>{disposed=true;clearTimeout(stateTimer);clearTimeout(themeTimer);});
  window.addEventListener('pageshow',event=>{if(event.persisted){disposed=false;themeSignature=null;pollState();pollTheme();}});
  window.liveWorkflow=Object.freeze({validIdentity,normalizeState,get selected(){return selected;}});
  $('progress-legend').replaceChildren(...Object.entries(renderer.states).map(([state,definition])=>{
    const item=el('li');item.title=definition.label;item.append(renderer.stateBadge(state));return item;
  }));
  render();pollState();pollTheme();
})();
