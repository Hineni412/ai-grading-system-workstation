KG.chainPositions = () => Object.fromEntries(KG.chainNodes.map((n,i) => [n.id,{x:22+254*Math.floor(i/5),y:56+73*(i%5),w:186,h:58}]));
KG.chainScope = state => {
  const seed = state.focus === 'all' ? new Set(state.nodes.map(n=>n.id)) : new Set(state.nodes.filter(n=>n.stage===state.focus).map(n=>n.id));
  if (state.neighbors) { seed.clear(); seed.add(state.node); }
  const included = new Set(seed);
  KG.chainLinks.forEach(l=>{if((state.kind==='all'||l.kind===state.kind)&&(seed.has(l.from)||seed.has(l.to))){included.add(l.from);included.add(l.to);}});
  return included;
};
KG.chainPath = (edge,pos) => {
  const a=pos[edge.from],b=pos[edge.to],ay=a.y+a.h/2,by=b.y+b.h/2;
  if(a.x===b.x){
    const right=edge.kind==='co',x=right?a.x+a.w:a.x,c=x+(right?25:-19-(Number(edge.id.slice(1))%3)*4);
    return {d:`M${x} ${ay} C${c} ${ay},${c} ${by},${x} ${by}`,lx:c,ly:(ay+by)/2};
  }
  const ax=a.x+a.w,bx=b.x,m=(ax+bx)/2;
  return {d:`M${ax} ${ay} C${m} ${ay},${m} ${by},${bx} ${by}`,lx:m,ly:(ay+by)/2};
};
KG.chainGraph = state => {
  const pos=KG.chainPositions(),included=KG.chainScope(state),selected=KG.chainLink(state.edge);
  const edges=KG.chainLinks.filter(l=>state.kind==='all'||l.kind===state.kind).map(l=>{
    const path=KG.chainPath(l,pos),active=state.edge===l.id,near=l.from===state.node||l.to===state.node;
    const dim=!included.has(l.from)||!included.has(l.to);
    return `<g class="chain-edge ${l.kind} ${active?'selected':''} ${near?'near':''} ${dim?'scope-dim':''}" role="button" tabindex="0" data-action="edge" data-edge="${l.id}" aria-pressed="${active}" aria-label="查看连线依据：${KG.escape(KG.chainNode(l.from).name)}${l.kind==='co'?'与':'到'}${KG.escape(KG.chainNode(l.to).name)}，${KG.linkKinds[l.kind].label}"><title>${KG.linkKinds[l.kind].label} · 点击查看依据 · ${l.review}</title><path class="edge-ink" d="${path.d}" ${l.kind!=='co'?`marker-end="url(#arrow-${l.kind})"`:''}></path><path class="edge-hit" d="${path.d}"></path>${active?`<g class="edge-label"><rect x="${path.lx-19}" y="${path.ly-10}" width="38" height="20" rx="5"></rect><text x="${path.lx}" y="${path.ly+4}" text-anchor="middle">${KG.linkKinds[l.kind].short}</text></g>`:''}</g>`;
  }).join('');
  const nodes=state.nodes.map(n=>{
    const p=pos[n.id],active=state.node===n.id&&!state.edge,edgeEnd=selected&&(selected.from===n.id||selected.to===n.id);
    const dim=!included.has(n.id)||(state.weakOnly&&!['weak','unsteady'].includes(n.tier)&&n.id!==state.node&&!edgeEnd);
    const top=p.y+(n.label.length===1?23:25);
    return `<g class="chain-node ${n.tier} ${n.kind} ${active?'selected':''} ${edgeEnd?'endpoint':''} ${dim?'scope-dim':''}" role="button" tabindex="0" data-action="node" data-node="${n.id}" aria-pressed="${active}" aria-label="${KG.escape(n.name)}，${n.kind==='type'?'题型':'知识点'}，${KG.tiers[n.tier].label}"><title>${KG.escape(n.path.join(' / '))} · ${KG.tiers[n.tier].label}</title><rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="${n.kind==='type'?5:15}"></rect>${n.label.map((line,i)=>`<text x="${p.x+p.w/2}" y="${top+i*22}" text-anchor="middle">${KG.escape(line)}</text>`).join('')}<text class="node-state-mark" x="${p.x+p.w-10}" y="${p.y+16}" text-anchor="middle">${({weak:'!',unsteady:'~',stable:'✓',insufficient:'?',none:'–'})[n.tier]}</text>${n.label.length===1?`<text class="node-meta" x="${p.x+p.w/2}" y="${p.y+51}" text-anchor="middle">${n.kind==='type'?'题型':'知识点'} · ${n.tier==='none'?'待测':KG.tiers[n.tier].short}</text>`:''}</g>`;
  }).join('');
  return `<svg class="chain-svg" viewBox="0 0 760 425" role="group" aria-label="整式运算、一元一次方程与一次函数的跨册知识关系"><defs>${['pre','apply'].map(k=>`<marker id="arrow-${k}" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto" markerUnits="strokeWidth"><path d="M0 0L6 3L0 6Z" class="arrow-${k}"></path></marker>`).join('')}</defs>${KG.chainStages.map((s,i)=>`<rect class="stage-band stage-${i}" x="${i*254+10}" y="5" width="210" height="416" rx="10"></rect><text class="stage-title" x="${i*254+115}" y="27" text-anchor="middle">${s.name}</text><text class="stage-book" x="${i*254+115}" y="44" text-anchor="middle">${s.book}</text>`).join('')}${edges}${nodes}</svg>`;
};
KG.chainNav = state => `<nav class="chain-nav" aria-label="主线范围"><p class="section-label">当前主线</p><button data-action="focus" data-focus="all" class="${state.focus==='all'?'active':''}" aria-pressed="${state.focus==='all'}"><strong>主线全景</strong><small>跨册看知识联系</small></button>${KG.chainStages.map((s,i)=>{
  const rows=state.nodes.filter(n=>n.stage===s.id),weak=rows.filter(n=>n.tier==='weak').length;
  return `<button data-action="focus" data-focus="${s.id}" class="${state.focus===s.id?'active':''}" aria-pressed="${state.focus===s.id}"><span class="stage-number">${i+1}</span><strong>${s.name}</strong><small>${s.book}${weak?` · ${weak} 项薄弱`:''}</small></button>`;
}).join('')}<div class="chain-nav-bottom"><button class="text-button" data-action="weak-list">${KG.icon('eye',15)} 先看薄弱点</button><p>点击环节突出相关内容。节点位置固定。</p></div></nav>`;
KG.chainRender = state => `<div class="relation-layout">${KG.chainNav(state)}<section class="chain-map-section" aria-label="知识关系画布"><header class="chain-map-head"><div><h3>${state.focus==='all'?'整式运算 → 方程 → 函数':KG.chainStage(state.focus).name}</h3><p>点节点看学生 · 点连线查依据</p></div><button class="icon-button" data-action="link-list" aria-label="查看所有连线依据" title="连线清单">${KG.icon('layers',18)}</button></header><div class="chain-controls"><div class="relation-filters" role="group" aria-label="连线种类">${[['all','全部'],...Object.entries(KG.linkKinds).map(([k,v])=>[k,v.short])].map(([k,label])=>`<button data-action="kind" data-kind="${k}" class="${state.kind===k?'active':''}" aria-pressed="${state.kind===k}"><i class="line-key ${k}"></i>${label}</button>`).join('')}</div><label><input type="checkbox" id="directNeighbors" ${state.neighbors?'checked':''}>仅突出直接关联</label></div><div class="chain-map-legend">${['weak','unsteady','stable','insufficient','none'].map(t=>`<span><i class="dot tier-${t}"></i>${t==='none'?'待测':KG.tiers[t].label}</span>`).join('')}<label><input id="weakOnly" type="checkbox" ${state.weakOnly?'checked':''}>突出需关注</label></div><div class="chain-paper">${KG.chainGraph(state)}</div><div class="chain-caption"><span>${KG.icon('info',14)} 圆角知识点 · 方角题型 · 连线待核实</span><button class="text-button" data-action="link-list">20 条连线依据 ${KG.icon('chevron-right',14)}</button></div></section>${KG.chainInspector(state)}</div>`;
