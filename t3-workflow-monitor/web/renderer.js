(() => {
  'use strict';
  const ns='http://www.w3.org/2000/svg';
  const el=(tag,text,className) => {
    const item=document.createElement(tag);
    if (text !== undefined) item.textContent=text;
    if (className) item.className=className;
    return item;
  };
  const svgEl=(tag,attrs) => {
    const item=document.createElementNS(ns,tag);
    for (const [key,value] of Object.entries(attrs)) item.setAttribute(key,value);
    return item;
  };
  function safeExternalURL(value) {
    // Recheck the pack's HTTPS-only grammar at the DOM boundary, before href.
    if (typeof value!=='string' || value.length>2048 || /[\s\\\u0000-\u001f\u007f-\u009f]/u.test(value)) return null;
    const match=/^https:\/\/([a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?)(?::([0-9]{1,5}))?(?:[/?#].*)?$/u.exec(value);
    if (!match || (match[2] && (+match[2]<1 || +match[2]>65535))) return null;
    try {
      const url=new URL(value);
      if (url.protocol!=='https:' || url.username || url.password || !url.hostname) return null;
      return value;
    } catch { return null; }
  }
  function create(root,catalog,options={}) {
    const states=Object.freeze(options.states || {}), impacts=new Set(options.runImpacts || []);
    function stateBadge(state) {
      const definition=states[state] || states.unknown;
      const badge=el('span',undefined,'state-badge state-tone');badge.dataset.state=Object.hasOwn(states,state)?state:'unknown';
      const symbol=el('span',definition.symbol);symbol.setAttribute('aria-hidden','true');
      badge.append(symbol,el('span',definition.label));return badge;
    }
    const $=id => root.querySelector('#'+id);
    const diagram=$('workflow-diagram'), viewport=$('diagram-viewport'), panel=$('workflow-detail');
    const content=$('detail-content'), copyDialog=$('manual-copy'), copyStatus=$('copy-status');
    const shapes=diagram.querySelector('.shapes'), edges=diagram.querySelector('.edges'), labels=diagram.querySelector('.labels');
    const definitions=new Map(), choices=[];
    for (const pack of catalog.packs) for (const workflow of pack.workflows) {
      const key=`${pack.id}@${pack.version}/${workflow.id}`;
      const entry={key,pack,workflow}; definitions.set(key,entry); choices.push(entry);
    }
    function resolve(reference) {
      if (typeof reference!=='string') return null;
      const match=/^([a-z][a-z0-9-]{0,31})(?:@([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}))?\/([a-z][a-z0-9-]{0,31})$/.exec(reference);
      if (!match) return null;
      return definitions.get(`${match[1]}@${match[2] || catalog.activeVersions[match[1]]}/${match[3]}`) || null;
    }
    const initial=resolve(options.initialWorkflow);
    let active=null, selectedId=null, graph=null, progress={}, runImpact=null, disposed=false;
    const buttons=new Map(), shapeNodes=new Map();
    const cleanups=[];
    function listen(target,name,handler,opts) { target.addEventListener(name,handler,opts); cleanups.push(()=>target.removeEventListener(name,handler,opts)); }
    function targetFor(ref) {
      if (!active || ref?.kind!=='workflow') return null;
      const packId=ref.packId || active.pack.id;
      const version=ref.version || (packId===active.pack.id ? active.pack.version : catalog.activeVersions[packId]);
      return resolve(`${packId}@${version}/${ref.workflowId}`);
    }
    function referenceLink(ref,text) {
      const label=text ?? ref?.label ?? 'Unavailable reference';
      if (ref?.kind==='external') {
        const url=safeExternalURL(ref.url);
        if (url) {
          const link=el('a',label,'reference-link'); link.href=url; link.target='_blank'; link.rel='noopener noreferrer'; return link;
        }
      } else {
        const target=targetFor(ref);
        if (target) {
          const link=el('a',label,'reference-link'); link.href='#workflow/'+target.key;
          link.addEventListener('click',event=>{if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {event.preventDefault(); navigate(target.key);}});
          return link;
        }
      }
      return el('span',label+' (unavailable reference)');
    }
    function renderBlocks(blocks) {
      const fragment=document.createDocumentFragment();
      const refs=new Map((active.workflow.references || []).map(ref=>[ref.id,ref]));
      for (const block of blocks || []) {
        let item;
        if (block.type==='paragraph') {
          item=el('p',undefined,block.tone==='source'?'source':'');
          for (const run of block.runs) {
            item.append(run.type==='reference' ? referenceLink(refs.get(run.refId),run.text) : el(run.type==='emphasis'?'strong':run.type==='code'?'code':'span',run.text));
          }
        } else if (block.type==='code') { item=el('pre'); item.append(el('code',block.text)); }
        else if (block.type==='references') {
          item=el('div',undefined,'resource-references');
          if (block.title) item.append(el('p',block.title,'reference-heading'));
          const list=el('ul');
          for (const refId of block.refIds) {
            const ref=refs.get(refId), li=el('li'); li.append(referenceLink(ref));
            if (ref?.description) li.append(el('span',ref.description,'source'));
            list.append(li);
          }
          item.append(list);
        } else if (block.type==='list') {
          item=el(block.ordered?'ol':'ul');
          for (const child of block.items) { const li=el('li'); li.append(renderBlocks(child.blocks)); item.append(li); }
        } else if (block.type==='routes' || block.type==='choices') {
          item=el('dl',undefined,'routes');
          for (const child of block.items) { const dd=el('dd'); dd.append(renderBlocks(child.blocks)); item.append(el('dt',child.label),dd); }
        } else { continue; }
        fragment.append(item);
      }
      return fragment;
    }
    function renderPanels(placement) {
      const fragment=document.createDocumentFragment();
      for (const item of active.workflow.panels || []) {
        if ((item.placement || 'workflow')!==placement && item.placement!=='both') continue;
        const section=el('section',undefined,'panel-blocks'); section.dataset.panel=item.id;
        section.append(el('h3',item.title),renderBlocks(item.blocks)); fragment.append(section);
      }
      return fragment;
    }
    function guideLabel(id) {
      const w=active.workflow;
      const ordered=[...new Set((w.checklistSections || []).flatMap(section=>section.guideIds))];
      const index=ordered.includes(id)?ordered.indexOf(id):Object.keys(w.guides).indexOf(id);
      return w.guides[id].displayLabel || String(index+1);
    }
    function stepMarkdown(id) {
      const guide=active?.workflow.guides[id];
      if (!guide) return '';
      return `## ${guideLabel(id)}. ${guide.title}\n\n${guide.takeaway}\n\n${guide.checks.map(check=>'- [ ] '+check).join('\n')}\n\nLeave with: ${guide.output}`;
    }
    function markdown() {
      if (!active) return '';
      const workflow=active.workflow;
      const sections=workflow.checklistSections?.length ? workflow.checklistSections : [{title:workflow.title,guideIds:Object.keys(workflow.guides)}];
      return sections.map(section=>['# '+section.title,...(section.introduction?[section.introduction]:[]),...section.guideIds.map(stepMarkdown)].join('\n\n')).join('\n\n');
    }
    async function copyText(text,label,button) {
      button.disabled=true;
      try {
        if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable');
        await navigator.clipboard.writeText(text); button.textContent='Copied'; copyStatus.textContent=label+' copied.';
      } catch {
        $('manual-copy-text').value=text; copyDialog.showModal(); $('manual-copy-text').focus(); $('manual-copy-text').select();
        copyStatus.textContent=label+' is ready for manual copying.';
      } finally { button.disabled=false; }
    }
    function download(text,name,type) {
      const url=URL.createObjectURL(new Blob([text],{type}));
      const link=el('a');link.href=url;link.download=name;document.body.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
      copyStatus.textContent='Download started.';
    }
    function markSelection() {
      for (const [id,button] of buttons) {
        button.setAttribute('aria-expanded',String(id===selectedId));
        shapeNodes.get(id)?.classList.toggle('selected',id===selectedId);
      }
    }
    function close(restoreFocus=false) {
      const previous=selectedId; selectedId=null;panel.hidden=true;markSelection();
      root.dispatchEvent(new CustomEvent('workflow:closed'));
      if (restoreFocus) buttons.get(previous)?.focus({preventScroll:true});
    }
    const clamp=(value,low,high)=>Math.max(low,Math.min(value,Math.max(low,high)));
    function reposition() {
      if (!selectedId || panel.hidden || matchMedia('(max-width:760px)').matches) return;
      const frame=viewport.getBoundingClientRect(), base=$('workflow-layout').getBoundingClientRect();
      const anchor=buttons.get(selectedId).getBoundingClientRect();
      const top=Math.max(frame.top,12), bottom=Math.min(frame.bottom,innerHeight-12);
      const sideSpace=Math.max(frame.right-12-anchor.right-16,anchor.left-16-frame.left-12);
      const width=Math.min(336,frame.width-24,sideSpace>=280?sideSpace:336);
      panel.style.width=width+'px';panel.style.maxHeight=Math.max(100,Math.min(540,bottom-top))+'px';
      const right=anchor.right+16, left=anchor.left-width-16;
      const placement=right+width<=frame.right-12?'right':left>=frame.left+12?'left':'below';
      const x=placement==='right'?right:placement==='left'?left:anchor.left+anchor.width/2-width/2;
      const y=placement==='below'?anchor.bottom+16:anchor.top-12;
      panel.dataset.placement=placement;
      panel.style.left=(clamp(x,frame.left+12,frame.right-width-12)-base.left)+'px';
      panel.style.top=(clamp(y,top,bottom-panel.offsetHeight)-base.top)+'px';
      panel.style.setProperty('--tail-y',clamp(anchor.top+anchor.height/2-(base.top+panel.offsetTop),24,panel.offsetHeight-24)+'px');
      panel.style.setProperty('--tail-x',clamp(anchor.left+anchor.width/2-(base.left+panel.offsetLeft),24,width-24)+'px');
      $('bubble-scroll-hint').hidden=content.scrollHeight<=content.clientHeight;
    }
    function openNode(id,keyboard=false) {
      const node=active?.workflow.nodes.find(item=>item.id===id); if (!node) return false;
      if (selectedId===id) {close(true);return true;}
      close();selectedId=id;
      const guide=active.workflow.guides[node.guideId];
      $('detail-title').textContent=guide?.title || node.label;
      $('detail-step').textContent=guide?`${guideLabel(node.guideId)} · ${active.workflow.title}`:active.workflow.title;
      content.replaceChildren();
      const state=el('p');state.id='detail-state';content.append(state);
      updateDetailState();
      if (guide) {
        const takeaway=el('div',undefined,'takeaway'); takeaway.append(el('p','The takeaway','takeaway-label'),el('p',guide.takeaway));
        const checks=el('ul');guide.checks.forEach(check=>checks.append(el('li',check)));
        content.append(takeaway,checks,el('p','Leave with: '+guide.output,'deliverable'));
      }
      if (node.delegation) {
        const delegation=el('section');delegation.append(el('h3','Delegation'));
        if (node.delegation.instructions) delegation.append(el('p',node.delegation.instructions));
        const refs=new Map((active.workflow.references || []).map(ref=>[ref.id,ref]));
        const list=el('ul');for(const refId of node.delegation.referenceIds) { const li=el('li');li.append(referenceLink(refs.get(refId)));list.append(li); }
        delegation.append(list);content.append(delegation);
      }
      const guidance=el('details',undefined,'technical-guidance');
      guidance.append(el('summary','Skills, tools, and decision rules'));
      const body=el('div');body.append(renderBlocks(guide?.details),renderPanels('guidance'));guidance.append(body);content.append(guidance);
      $('copy-step').disabled=!guide;$('copy-step-prompt').disabled=!guide;
      $('copy-step').textContent='Copy step';$('copy-step-prompt').textContent='Copy prompt';
      content.scrollTop=0;panel.hidden=false;markSelection();reposition();
      if (keyboard) $('close-detail').focus({preventScroll:true});
      root.dispatchEvent(new CustomEvent('workflow:detail',{detail:{nodeId:id}}));return true;
    }
    function measure(node) {
      const button=buttons.get(node.id);
      const w=node.kind==='decision'?Math.min(240,Math.max(128,node.label.length*6+20)):node.kind==='branch'?Math.min(140,Math.max(82,node.label.length*6+16)):node.kind==='start'||node.kind==='end'?146:244;
      button.style.width=w+'px';button.style.height='auto';
      const h=Math.max(node.kind==='decision'?90:node.kind==='start'||node.kind==='end'?44:58,button.scrollHeight+(node.kind==='decision'?16:4));
      return {w,h};
    }
    function layout() {
      if (!active || disposed) return;
      graph=window.WorkflowLayout.layoutGraph(active.workflow,viewport.clientWidth,measure);
      diagram.style.width=graph.width+'px';diagram.style.height=graph.height+'px';
      diagram.querySelector('svg').setAttribute('viewBox',`0 0 ${graph.width} ${graph.height}`);
      shapes.replaceChildren();edges.replaceChildren();labels.replaceChildren();shapeNodes.clear();
      for (const [index,edge] of active.workflow.edges.entries()) {
        const route=window.WorkflowLayout.routeEdge(edge,graph,index);
        const path=svgEl('path',{d:route.d,class:'edge','marker-end':'url(#workflow-arrow)'});
        path.dataset.from=edge.from;path.dataset.to=edge.to;edges.append(path);
        const text=(viewport.clientWidth<600?edge.compactLabel:null) || edge.label;
        if(text){const label=svgEl('text',{x:route.x,y:route.y,class:'edge-label','text-anchor':route.anchor || 'middle'});label.textContent=text;labels.append(label);}
      }
      const phaseMap=new Map((active.workflow.phases || []).map(phase=>[phase.id,phase.color]));
      for (const node of active.workflow.nodes) {
        const {x,y,w,h}=graph.geometry.get(node.id);
        const shape=node.kind==='decision'?svgEl('polygon',{points:`${x},${y-h/2} ${x+w/2},${y} ${x},${y+h/2} ${x-w/2},${y}`}):svgEl('rect',{x:x-w/2,y:y-h/2,width:w,height:h,rx:node.kind==='start'||node.kind==='end'?h/2:6});
        shape.setAttribute('class','node-shape phase-'+(phaseMap.get(node.phase)||'neutral'));shape.dataset.node=node.id;shapeNodes.set(node.id,shape);shapes.append(shape);
        Object.assign(buttons.get(node.id).style,{left:(x-w/2)+'px',top:(y-h/2)+'px',width:w+'px',height:h+'px'});
      }
      for (const phase of graph.phaseLabels) {
        const label=svgEl('text',{x:24,y:phase.y,class:'phase-label'});label.textContent=phase.label;
        const dot=svgEl('circle',{cx:12,cy:phase.y-4,r:3,class:'phase-dot phase-'+phase.color});labels.append(dot,label);
      }
      setEvidence(progress,runImpact);markSelection();reposition();root.dispatchEvent(new CustomEvent('workflow:layout'));
    }
    function setEvidence(reportedProgress={},impact=null) {
      progress=reportedProgress || {};runImpact=impacts.has(impact)?impact:null;
      for (const [id,shape] of shapeNodes) {
        const state=Object.hasOwn(progress,id) && Object.hasOwn(states,progress[id])?progress[id]:null;
        delete shape.dataset.progress;delete shape.dataset.impact;
        const button=buttons.get(id),node=active.workflow.nodes.find(node=>node.id===id);
        delete button.dataset.state;delete button.dataset.stateSymbol;button.classList.remove('state-tone');
        let description='';
        if (state) {
          if(!['pending','unknown'].includes(state))shape.dataset.progress=state;
          description='Reported '+state;
          const effective=effectiveState(id);button.classList.add('state-tone');button.dataset.state=effective;button.dataset.stateSymbol=states[effective].symbol;
        }
        if (['ongoing','waiting','blocked'].includes(state) && runImpact) {shape.dataset.impact=runImpact;description=`Run ${runImpact}; this step was reported active`;}
        button.setAttribute('aria-label',node.label+(description?'. '+description:''));button.title=description;
      }
      updateDetailState();
    }
    function effectiveState(id) {
      const state=Object.hasOwn(progress,id) && Object.hasOwn(states,progress[id])?progress[id]:'unknown';
      return ['ongoing','waiting','blocked'].includes(state) && runImpact?runImpact:state;
    }
    function updateDetailState() {
      const target=$('detail-state');if(!selectedId || !target)return;
      const state=effectiveState(selectedId), badge=stateBadge(state);
      if(state==='unknown')badge.lastChild.textContent='No reported progress';
      target.replaceChildren(badge);
      if(runImpact && ['ongoing','waiting','blocked'].includes(progress[selectedId]))target.append(document.createTextNode(' · Run '+states[runImpact].label.toLowerCase()+'; step reported '+states[progress[selectedId]].label.toLowerCase()));
    }
    function select(reference,reason='No workflow selected') {
      const next=resolve(reference);
      if (next?.key===active?.key && next) return true;
      close();active=next;progress={};runImpact=null;
      for (const button of buttons.values()) button.remove();buttons.clear();shapeNodes.clear();shapes.replaceChildren();edges.replaceChildren();labels.replaceChildren();
      $('workflow-empty').hidden=!!next;$('workflow-empty').textContent=next?'':reason;
      $('workflow-layout').hidden=!next;$('reuse-kit').hidden=!next;$('active-workflow-title').textContent=next?.workflow.title || 'Workflow unavailable';
      root.dataset.workflow=next?.workflow.id || '';root.dataset.workflowRef=next?.key || '';
      $('workflow-origin').textContent=next?`${next.pack.title} · ${next.pack.version}`:'';
      $('active-workflow-description').textContent=next?.workflow.description || '';$('workflow-panels').replaceChildren();
      for (const id of ['copy-workflow','download-checklist','copy-starter-brief']) $(id).disabled=!next;
      for (const button of $('workflow-navigation').querySelectorAll('button')) {
        if (button.dataset.reference===next?.key) button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
      }
      $('back-to-main').hidden=!initial || !next || next.key===initial.key;
      if (!next) { $('starter-brief').textContent='';return false; }
      $('workflow-panels').append(renderPanels('workflow'));$('starter-brief').textContent=next.workflow.starterBrief;
      copyStatus.textContent='Click a node for its guidance and copy actions.';
      for (const node of next.workflow.nodes) {
        const button=el('button',undefined,'graph-node '+node.kind);button.type='button';button.dataset.node=node.id;
        button.setAttribute('aria-controls','workflow-detail');button.setAttribute('aria-haspopup','dialog');
        button.append(el('span',node.label));if(node.caption)button.append(el('span',node.caption,'node-caption'));
        button.addEventListener('click',event=>openNode(node.id,event.detail===0));buttons.set(node.id,button);diagram.append(button);
      }
      viewport.scrollLeft=0;layout();root.dispatchEvent(new CustomEvent('workflow:changed',{detail:{id:next.workflow.id,reference:next.key}}));return true;
    }
    function navigate(reference) {
      select(reference,'Unknown workflow reference');
      try { history.pushState(null,'','#workflow/'+reference); } catch { /* Selection also works in restricted file viewers. */ }
      $('active-workflow-title').scrollIntoView({block:'start'});
    }
    function fromHash() {
      if (!location.hash.startsWith('#workflow/')) return initial?.key;
      const ref=location.hash.slice(10);
      return ref.includes('/')?ref:initial?`${initial.pack.id}@${initial.pack.version}/${ref}`:ref;
    }
    $('download-reference').hidden=!options.referenceHTML;
    $('workflow-navigation').replaceChildren();
    for (const entry of choices) {
      const button=el('button',entry.workflow.title,'panel-button workflow-link');button.type='button';button.dataset.workflow=entry.workflow.id;button.dataset.reference=entry.key;
      if(catalog.packs.length>1)button.append(el('small',entry.pack.title+' '+entry.pack.version));
      button.addEventListener('click',()=>navigate(entry.key));$('workflow-navigation').append(button);
    }
    listen($('back-to-main'),'click',()=>{if(initial)navigate(initial.key);});
    listen($('close-detail'),'click',()=>close(true));
    listen($('copy-workflow'),'click',event=>copyText(markdown(),'Workflow',event.currentTarget));
    listen($('copy-starter-brief'),'click',event=>copyText(active.workflow.starterBrief,'Starter brief',event.currentTarget));
    listen($('copy-step'),'click',event=>{const node=active.workflow.nodes.find(node=>node.id===selectedId);if(node?.guideId)copyText(stepMarkdown(node.guideId),'Step',event.currentTarget);});
    listen($('copy-step-prompt'),'click',event=>{const node=active.workflow.nodes.find(node=>node.id===selectedId);if(node?.guideId)copyText(active.workflow.guides[node.guideId].prompt+'\n\nTask: [Describe your task.]','Prompt',event.currentTarget);});
    listen($('download-checklist'),'click',()=>download(markdown()+'\n',active.workflow.id+'-checklist.md','text/markdown;charset=utf-8'));
    listen($('download-reference'),'click',()=>download(options.referenceHTML,'workflow-reference.html','text/html;charset=utf-8'));
    listen(content,'toggle',reposition,true);
    listen(window,'hashchange',()=>select(fromHash(),'Unknown workflow reference'));
    listen(window,'popstate',()=>select(fromHash(),'Unknown workflow reference'));
    listen(window,'scroll',()=>{if (selectedId && !$('mobile-detail-sheet').open) { const rect=buttons.get(selectedId).getBoundingClientRect(); if(rect.bottom<0 || rect.top>innerHeight)close();else reposition();}},{passive:true});
    listen(viewport,'scroll',reposition,{passive:true});
    listen(document,'keydown',event=>{if(event.key==='Escape' && selectedId && !copyDialog.open && !$('mobile-detail-sheet').open){event.preventDefault();close(true);}});
    listen(document,'click',event=>{if(selectedId && !copyDialog.open && !$('mobile-detail-sheet').open && !panel.contains(event.target) && !event.target.closest('.graph-node'))close();});
    const observer=new ResizeObserver(layout);observer.observe(viewport);
    select(options.followHash===false?options.initialWorkflow:fromHash(),options.initialWorkflow?'Unknown workflow reference':'No workflow selected');
    return Object.freeze({select,openNode,close,reposition,setEvidence,markdown,stepMarkdown,resolve,states,stateBadge,
      locate(id){const button=buttons.get(id);if(!button)return false;button.scrollIntoView({block:'center',inline:'center'});button.focus({preventScroll:true});return true;},
      get selection(){return active?.key || null;},get catalogRevision(){return catalog.revision;},
      destroy(){disposed=true;observer.disconnect();cleanups.forEach(cleanup=>cleanup());close();}
    });
  }
  window.WorkflowRenderer=Object.freeze({create,safeExternalURL});
})();
