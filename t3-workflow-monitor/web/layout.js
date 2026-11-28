/* Layout owns geometry only. Edges describe topology, never progress. */
(() => {
  'use strict';
  function ranksFor(workflow) {
    const outgoing = new Map(workflow.nodes.map(node => [node.id, []]));
    workflow.edges.forEach(edge => outgoing.get(edge.from).push(edge));
    const depth=new Map([[workflow.entryNode,0]]), queue=[workflow.entryNode];
    for (let cursor=0;cursor<queue.length;cursor++) {
      for (const edge of outgoing.get(queue[cursor])) if (!depth.has(edge.to)) {
        depth.set(edge.to,depth.get(edge.from)+1);queue.push(edge.to);
      }
    }
    const visited=new Set(), active=new Set(), backward=new Set(), order=[];
    function visit(id) {
      visited.add(id);active.add(id);
      for (const edge of outgoing.get(id)) {
        const hintedRetry=['side-left','side-right'].includes(edge.route) && depth.get(edge.to)<=depth.get(id);
        if (hintedRetry || active.has(edge.to)) backward.add(edge);
        else if (!visited.has(edge.to)) visit(edge.to);
      }
      active.delete(id);order.push(id);
    }
    visit(workflow.entryNode);
    const ranks = new Map(workflow.nodes.map(node => [node.id, 0]));
    // Cut feedback edges only for ranking. Draw every original edge, including
    // retries. Longest-path ranks keep DAG joins below all their input branches.
    for (const id of order.reverse()) for (const edge of outgoing.get(id)) {
      if (!backward.has(edge)) ranks.set(edge.to,Math.max(ranks.get(edge.to),ranks.get(id)+1));
    }
    workflow.nodes.forEach(node => {
      if (node.layout?.rank !== undefined) ranks.set(node.id, node.layout.rank);
    });
    return ranks;
  }
  function layoutGraph(workflow, viewportWidth, measure) {
    const ranks = ranksFor(workflow), rows = new Map();
    for (const node of workflow.nodes) {
      const rank = ranks.get(node.id);
      if (!rows.has(rank)) rows.set(rank, []);
      rows.get(rank).push(node);
    }
    const automaticRows=new Set();
    for (const row of rows.values()) {
      const columns=row.map(node=>node.layout?.column).filter(value=>value!==undefined).sort((a,b)=>a-b);
      if (columns.length!==row.length || columns.some((column,index)=>index && column-columns[index-1]<.05)) automaticRows.add(row);
    }
    const sizes = new Map(workflow.nodes.map(node => [node.id, measure(node)]));
    let width = Math.max(280, viewportWidth);
    for (const row of rows.values()) {
      if (automaticRows.has(row)) width = Math.max(width, Math.max(...row.map(node=>sizes.get(node.id).w))*row.length+28*(row.length+1));
    }
    const xFor = (node, index, row) => {
      const column = automaticRows.has(row) ? (index+.5)/row.length : node.layout.column;
      const half = sizes.get(node.id).w / 2;
      return Math.max(half + 18, Math.min(width - half - 18, column * width));
    };
    function rowCollides(row) {
      const boxes=row.map((node,index)=>({x:xFor(node,index,row),w:sizes.get(node.id).w})).sort((a,b)=>a.x-b.x);
      return boxes.some((box,index)=>index && box.x-box.w/2<boxes[index-1].x+boxes[index-1].w/2+12);
    }
    // Relative hints may put two cards too close. Try a bounded widening, then
    // use separated lanes for any row still colliding, rather than overlap cards.
    for (let attempt=0;attempt<100 && [...rows.values()].some(rowCollides);attempt++) width+=32;
    for (const row of rows.values()) if (rowCollides(row)) {
      automaticRows.add(row);
      width=Math.max(width,Math.max(...row.map(node=>sizes.get(node.id).w))*row.length+28*(row.length+1));
    }
    const geometry = new Map();
    let y = 36;
    const phases = new Map((workflow.phases || []).map(phase => [phase.id, phase]));
    const phaseLabels = [];
    const seenPhases = new Set();
    for (const [,row] of [...rows].sort((a,b) => a[0]-b[0])) {
      const newPhases = [...new Set(row.map(node => node.phase))].filter(id => phases.has(id) && !seenPhases.has(id));
      for (const id of newPhases) {
        phaseLabels.push({...phases.get(id), y:y+6}); seenPhases.add(id); y+=28;
      }
      const height = Math.max(...row.map(node => sizes.get(node.id).h));
      row.forEach((node,index) => geometry.set(node.id,{...sizes.get(node.id),x:xFor(node,index,row),y:y+height/2}));
      y += height + 44;
    }
    return {width,height:y,geometry,phaseLabels};
  }
  function routeEdge(edge, graph, lane) {
    const a=graph.geometry.get(edge.from), b=graph.geometry.get(edge.to);
    const gap=20, right=edge.route==='side-right', left=edge.route==='side-left';
    if (a.y===b.y && edge.from!==edge.to) {
      const side=b.x>a.x?1:-1;
      return {d:`M ${a.x+side*a.w/2} ${a.y} H ${b.x-side*b.w/2-side*3}`,x:(a.x+b.x)/2,y:a.y-12};
    }
    if (right || left || b.y < a.y || edge.from===edge.to) {
      const side=left ? -1 : 1;
      const x=side<0 ? 8+lane%3*4 : graph.width-8-lane%3*4;
      const ay=a.y, by=b.y-b.h/2-gap;
      return {d:`M ${a.x+side*a.w/2} ${ay} H ${x} V ${by} H ${b.x} V ${b.y-b.h/2-3}`,x:x-side*8,y:(ay+by)/2,anchor:side<0?'start':'end'};
    }
    const sy=a.y+a.h/2, ty=b.y-b.h/2-3;
    const middle=ty-gap;
    return {d:`M ${a.x} ${sy} V ${middle} H ${b.x} V ${ty}`,x:(a.x+b.x)/2+10,y:middle-9,anchor:'start'};
  }
  window.WorkflowLayout = Object.freeze({layoutGraph,routeEdge});
})();
