document.addEventListener('DOMContentLoaded', () => {
  'use strict';
  const root=document.getElementById('agent-workflow');
  const data=JSON.parse(document.getElementById('workflow-comparison').textContent);
  const workflow=window.agentWorkflow;
  const jumps=document.getElementById('comparison-jumps');
  const content=document.getElementById('detail-content');
  const panel=document.getElementById('workflow-detail');
  const viewport=document.getElementById('diagram-viewport');
  const guide=root.querySelector('.workflow-options');
  const guidePanel=guide.querySelector(':scope > div');
  const desktop=matchMedia('(min-width:761px)');
  guidePanel.classList.add('comparison-guide-bubble');
  const current=()=>data[root.dataset.workflow];
  let selectedGuide=null;
  let selectedNode=null;

  const clamp=(value,min,max)=>Math.max(min,Math.min(value,Math.max(min,max)));
  function placeBubble(bubble,anchor,below=false) {
    const bounds=root.getBoundingClientRect();
    const left=Math.max(12,bounds.left),right=Math.min(innerWidth-12,bounds.right);
    const sideRight=right-anchor.right-16,sideLeft=anchor.left-left-16;
    const sideSpace=Math.max(sideRight,sideLeft);
    let placement;
    if (!below && sideSpace>=360) placement=sideRight>=sideLeft?'right':'left';
    else placement=innerHeight-anchor.bottom>=anchor.top?'below':'above';
    const width=Math.min(640,right-left,['right','left'].includes(placement)?sideSpace:Infinity);
    const room=placement==='below'?innerHeight-anchor.bottom-28:placement==='above'?anchor.top-28:innerHeight-24;
    bubble.style.width=width+'px';
    bubble.style.maxHeight=Math.max(120,Math.min(680,room))+'px';
    const height=bubble.offsetHeight;
    const x=placement==='right'?anchor.right+16:placement==='left'?anchor.left-width-16:below?anchor.right-width:anchor.left+(anchor.width-width)/2;
    const y=placement==='below'?anchor.bottom+16:placement==='above'?anchor.top-height-16:anchor.top-12;
    const actualX=clamp(x,left,right-width),actualY=clamp(y,12,innerHeight-height-12);
    bubble.style.left=actualX+'px';bubble.style.top=actualY+'px';
    bubble.dataset.placement=placement;
    bubble.style.setProperty('--tail-x',clamp(anchor.left+anchor.width/2-actualX,24,width-24)+'px');
    bubble.style.setProperty('--tail-y',clamp(anchor.top+anchor.height/2-actualY,24,height-24)+'px');
    return {x:clamp(anchor.left+anchor.width/2,actualX+24,actualX+width-24)-7,y:placement==='below'?actualY-7:actualY+height-7,placement};
  }

  function placeBubbles() {
    if (!desktop.matches) { guidePanel.removeAttribute('style'); return; }
    const node=selectedNode && root.querySelector(`.graph-node[data-node="${selectedNode}"]`);
    if (!panel.hidden && node) {
      placeBubble(panel,node.getBoundingClientRect());
      document.getElementById('bubble-scroll-hint').hidden=content.scrollHeight<=content.clientHeight;
    }
    if (guide.open) {
      const tail=placeBubble(guidePanel,guide.querySelector('summary').getBoundingClientRect(),true);
      guide.dataset.placement=tail.placement;
      guide.style.setProperty('--guide-tail-x',tail.x+'px');
      guide.style.setProperty('--guide-tail-y',tail.y+'px');
    }
  }

  function mark() {
    const view=current();
    if (!view) return;
    for (const element of root.querySelectorAll('.graph-node,.node-shape')) {
      const changed=!!view.guides[view.nodes[element.dataset.node]];
      element.classList.toggle('comparison-changed',changed);
      if (changed && element.matches('button')) {
        const label=element.getAttribute('aria-label') || '';
        if (!label.endsWith('Guidance changed.')) element.setAttribute('aria-label',label+'. Guidance changed.');
      }
    }
  }

  function detail(event) {
    const view=current();
    if (!view) return;
    selectedGuide=view.nodes[event.detail.nodeId];
    selectedNode=event.detail.nodeId;
    if (desktop.matches) guide.open=false;
    const change=view.guides[selectedGuide];
    for (const button of jumps.querySelectorAll('button')) button.setAttribute('aria-pressed',String(button.dataset.guide===selectedGuide));
    if (change) {
      const sources=content.querySelector('.technical-guidance');
      const template=document.createElement('template');
      template.innerHTML=change.html;
      content.replaceChildren(template.content);
      const note=document.createElement('p');
      note.className='comparison-note';
      note.textContent='Crossed out: removed. Underlined: added. Copy actions use the simplified version.';
      content.prepend(note);
      if (sources) {
        sources.querySelector('summary').textContent='Full simplified guidance and source links';
        content.append(sources);
      }
      document.getElementById('detail-step').textContent+=' · Changed';
      document.getElementById('copy-step').textContent='Copy step (new)';
      document.getElementById('copy-step-prompt').textContent='Copy prompt (new)';
    } else {
      const note=document.createElement('p');
      note.className='comparison-note';
      note.textContent='Unchanged in both versions.';
      content.prepend(note);
    }
    workflow.reposition();
    placeBubbles();
  }

  function changed() {
    const view=current();
    selectedGuide=null;
    jumps.replaceChildren();
    if (!view) return;
    const label=document.createElement('span');
    const changes=view.order.map(key=>[key,view.guides[key]]);
    label.textContent=changes.length?`Changed steps in this view (${changes.length}):`:'No guidance changes in this role.';
    jumps.append(label);
    for (const [key,change] of changes) {
      const button=document.createElement('button');
      button.type='button';button.className='panel-button';button.textContent=change.label;
      button.dataset.guide=key;button.title=change.title;
      button.setAttribute('aria-label','Compare '+change.label+': '+change.title);
      button.setAttribute('aria-pressed','false');
      button.addEventListener('click',event=>{
        event.stopPropagation();
        if (selectedGuide===key) workflow.close();
        workflow.locate(change.nodeId);workflow.openNode(change.nodeId,true);
      });
      jumps.append(button);
    }
    mark();
    // On phones the diagram stays visible until the reader chooses a node.
    if (!matchMedia('(max-width:760px)').matches) {
      const first=changes[0]?.[1].nodeId || Object.keys(view.nodes).find(id=>id.includes('step-'));
      const selectedView=root.dataset.workflow;
      if (first) setTimeout(()=>{
        if (root.dataset.workflow===selectedView) workflow.openNode(first);
      },0);
    }
  }
  root.addEventListener('workflow:detail',detail);
  root.addEventListener('workflow:changed',changed);
  root.addEventListener('workflow:layout',mark);
  root.addEventListener('workflow:layout',placeBubbles);
  root.addEventListener('workflow:closed',()=>{
    selectedGuide=null;
    selectedNode=null;
    for (const button of jumps.querySelectorAll('button')) button.setAttribute('aria-pressed','false');
  });
  guide.addEventListener('toggle',()=>{
    if (guide.open && desktop.matches) workflow.close();
    placeBubbles();
  });
  document.addEventListener('click',event=>{
    if (desktop.matches && guide.open && !guide.contains(event.target)) guide.open=false;
  });
  document.addEventListener('keydown',event=>{
    if (desktop.matches && guide.open && event.key==='Escape') {
      event.preventDefault();guide.open=false;guide.querySelector('summary').focus();
    }
  });
  window.addEventListener('resize',placeBubbles);
  window.addEventListener('scroll',placeBubbles,{passive:true});
  viewport.addEventListener('scroll',placeBubbles,{passive:true});
  content.addEventListener('toggle',placeBubbles,true);
  desktop.addEventListener('change',placeBubbles);
  changed();
});
