/* 独立原型，两个对照区分别保存本页内的操作状态。 */
const designs = {
  A: { title: '按动作用途区分', tag: '已采用 A', reason: '详情用方向箭头和淡底表示开合。答案用书本图标和细框表示打开阅读窗口。短小的行内操作用细下划线，在多行内容里也能认出。' },
  B: { title: '每个操作都描边', tag: '备选方案 B', reason: '所有可点文字都有轮廓，第一次使用时容易辨认。切到「训练题位」可以看到，每行四个按钮会占用更多视觉空间。' },
  C: { title: '把操作集中到一处', tag: '备选方案 C', reason: '保留眼前最常用的动作，把其余操作收进一个常显按钮。页面更简洁，打开答案、替换题目等操作会多一次点击。' }
};
const scenes = {
  card: { place:'题库 › 题卡', before:'截图中的样式', note:'左栏复原截图中的两种入口。正式题卡已将详情和答案并列，19 处答案窗口都使用书本图标和细边框。' },
  list: { place:'出训练 › 个人草稿 › 推荐题位', before:'改动前的样式', note:'选用个人草稿里的四种操作演示列表密度。试着锁定一道题，观察「替换」和「排除」的禁用状态。' },
  row: { place:'题库 › 标签与详情 › 典型错法', before:'改动前的样式', note:'修改前，鼠标或键盘焦点进入错法行才显示操作。方案 A 让「调整」和「驳回」在每行常显。' }
};
const questions = [
  {text:'一次函数 y = 2x − 3 的图像与 x 轴交点的横坐标是多少？', topic:'一次函数', answer:'横坐标为 3/2。', proof:'点在 x 轴上时，纵坐标 y = 0。代入得 2x − 3 = 0，解得 x = 3/2。'},
  {text:'直角三角形的两条直角边长分别为 3 和 4，求斜边长。', topic:'勾股定理', answer:'斜边长为 5。', proof:'由勾股定理，斜边长的平方为 3² + 4² = 25。边长取正值，所以斜边长为 5。'},
  {text:'函数 y = −x + 4 的图像与 y 轴交于哪一点？', topic:'一次函数', answer:'交点为 (0, 4)。', proof:'在 y 轴上 x = 0。代入 y = −x + 4，得到 y = 4。'}
];
const iconPaths = {
  down:'<path d="m6 9 6 6 6-6"/>', book:'<path d="M12 6c-3-2-6-2-10-1v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1Z"/><path d="M12 6v14"/>',
  more:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.2"/>'
};
function icon(name) {
  return '<svg class="' + (name === 'down' ? 'turn' : '') + '" aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + iconPaths[name] + '</svg>';
}
function safeText(value) {
  return String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
}
function newSide() {
  return { expanded:true, menu:'', drafts:[0,1].map(q=>({q,locked:false,removed:false})),
    mistakes:[{name:'把横坐标和纵坐标互换',removed:false},{name:'移项时漏改符号',removed:false}] };
}
const sides = { before:newSide(), after:newSide() };
function control(id,label,shape,options={}) {
  const { graphic,expanded,controls,disabled,popup,danger,pressed } = options;
  return '<button type="button" data-act="'+id+'" class="'+shape+(danger?' danger-action':'')+'"'+
    (expanded === undefined?'':' aria-expanded="'+expanded+'"')+(controls?' aria-controls="'+controls+'"':'')+
    (pressed === undefined?'':' aria-pressed="'+pressed+'"')+(popup?' aria-haspopup="dialog"':'')+(disabled?' disabled':'')+'>'+
    (graphic?icon(graphic):'')+'<span class="btn-text">'+safeText(label)+'</span></button>';
}
function moreActions(side, key, label, actions) {
  const open=sides[side].menu===key, id=side+'-menu-'+key;
  return control('menu:'+key,label,'menu-trigger',{graphic:'more',expanded:open,controls:id})+
    '<div id="'+id+'" class="action-menu" role="group" aria-label="'+label+'"'+(open?'':' hidden')+'>'+actions+'</div>';
}
function card(side, style) {
  const expanded=sides[side].expanded, detailId=side+'-detail';
  const fold=control('fold',expanded?'收起详情':(style==='old'?'标签与详情':'展开详情'),style==='old'?'ghost':style==='B'?'outline-action':'fold-action',{graphic:'down',expanded,controls:detailId});
  const answer=control('answer',style==='old'?'答案与解析':'查看答案与解析',style==='old'?'ghost':style==='C'?'menu-item':'outline-action',{graphic:style==='old'?'':'book',popup:true});
  const body='<div id="'+detailId+'" class="details-area"'+(expanded?'':' hidden')+'><strong>判定点</strong><p>令 y = 0，求出图像与 x 轴交点的横坐标。</p></div>';
  const ops=style==='C'?fold+moreActions(side,'card','题目操作',answer):fold+(style==='old'&&!expanded?'':answer);
  return '<div class="qline"><h3>第 8 题</h3><span>八年级数学 · 示例卷</span></div><p class="stem">'+questions[0].text+'</p>'+
    '<div class="tagline"><span class="tag">填空题</span><span class="tag">难度 3</span><span class="tag topic">一次函数</span></div>'+
    '<div class="statline"><span>题型掌握 <b>68%</b></span><span>需关注 8/25 人 <span class="meter" aria-hidden="true"><i></i></span></span></div>'+
    '<div class="acts'+(style==='old'?' before-actions':'')+'">'+ops+'</div>'+body;
}
function draftList(side,style) {
  const state=sides[side];
  return '<div class="subhead"><h3>个人训练草稿</h3><span>示例题位</span></div>'+state.drafts.map((row,i)=>{
    if(row.removed)return '<div class="removed-row">第 '+(i+1)+' 题已排除。 '+control('restore:'+i,'撤销','text-action')+'</div>';
    const shape=style==='old'?'ghost':style==='B'?'outline-action':'text-action';
    const preview=control('preview:'+i,'预览',style==='A'?'outline-action':shape,{graphic:style==='A'?'book':'',popup:true});
    const lock=control('lock:'+i,row.locked?'解锁':'锁定',shape,{pressed:row.locked});
    const alt=control('replace:'+i,'替换',shape,{disabled:row.locked})+control('exclude:'+i,'排除',shape,{disabled:row.locked,danger:style!=='old'});
    const actions=style==='C'?preview+moreActions(side,'draft-'+i,'题位操作',lock+alt):preview+lock+alt;
    return '<div class="draft-row"><div class="draft-title"><strong>第 '+(i+1)+' 题</strong><span>'+questions[row.q].topic+'</span>'+(row.locked?'<small class="row-state">已锁定</small>':'')+'</div><p class="small-note">'+questions[row.q].text+'</p><div class="list-actions">'+actions+'</div></div>';
  }).join('');
}
function mistakeList(side,style) {
  return '<div class="subhead"><h3>典型错法</h3><span>教师核对</span></div>'+sides[side].mistakes.map((row,i)=>{
    if(row.removed)return '<div class="removed-row">已驳回这条错法。 '+control('undo:'+i,'撤销','text-action')+'</div>';
    const shape=style==='old'?'ghost':style==='B'?'outline-action':'text-action';
    const buttons=control('edit:'+i,'调整',shape,{popup:true})+control('reject:'+i,'驳回',shape,{danger:style!=='old'});
    return '<div class="mistake-row'+(style==='old'?' hide-at-rest':'')+'"><strong>'+safeText(row.name)+'</strong><p>'+(i?'移到等号另一边后仍沿用原符号。':'把求 x 轴交点的条件写为 x = 0。')+'</p><div class="inline-tools">'+(style==='C'?moreActions(side,'mistake-'+i,'错法操作',buttons):buttons)+'</div></div>';
  }).join('');
}
