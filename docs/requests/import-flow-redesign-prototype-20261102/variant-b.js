/* 版式 B · 左侧清单工作台 */
window.VariantB = (function () {
  var P, esc, icon;

  function itemStatus(k) {
    var a = P.state.analysis, i = P.state.imp, dv = P.derive();
    switch (k) {
      case 'i1': return { st: 'done', m: '已创建' };
      case 'i2': return { st: 'done', m: '20 题' };
      case 'i3':
        if (a === 'done') return { st: 'done', m: '20/20 已入库' };
        if (a === 'running') return { st: 'todo', m: '进行中' };
        if (a === 'blocked') return { st: 'warn', m: '2 题待处理' };
        return { st: 'todo', m: '未开始' };
      case 'sheet':
        return i === 'empty' ? { st: 'todo', m: '待上传' } : { st: 'done', m: '1 份 · 91 行' };
      case 'students':
        if (i === 'empty') return { st: 'todo', m: '—' };
        if (i === 'pending' && dv.unresolvedLeft) return { st: 'warn', m: dv.unresolvedLeft + ' 行待对应' };
        return { st: 'done', m: (i === 'pending' ? 84 + (2 - dv.unresolvedLeft) : 86) + ' 人' };
      case 'scores':
        if (i === 'empty') return { st: 'todo', m: '—' };
        if (i === 'pending') return { st: 'warn', m: (1 + (dv.full19 == null ? 1 : 0)) + ' 题需核对' };
        return { st: 'done', m: '100 分 · 一致' };
      case 'cards': return { st: 'todo', m: '可选' };
    }
  }

  var GROUPS = [
    { t: '准备题目', items: [
      { k: 'i1', l: '考试信息', step: 'draft' },
      { k: 'i2', l: '试卷与答案', step: 'source' },
      { k: 'i3', l: '分析入库', step: 'analysis' } ] },
    { t: '导入成绩', items: [
      { k: 'sheet', l: '成绩表', step: 'import', n: 4 },
      { k: 'students', l: '学生对应', step: 'import', n: 5 },
      { k: 'scores', l: '题目与满分', step: 'import', n: 6 },
      { k: 'cards', l: '答题卡', step: 'import', n: 7 } ] }
  ];

  function curItem() {
    if (P.state.step === 'import') return P.memo('bItem', 'sheet');
    return { draft: 'i1', source: 'i2', analysis: 'i3' }[P.state.step];
  }

  function checklist() {
    var cur = curItem();
    var locked = P.state.analysis !== 'done';
    var html = GROUPS.map(function (g) {
      var items = g.items.map(function (it, idx) {
        var s = itemStatus(it.k);
        var isLocked = it.step === 'import' && locked;
        var icn = isLocked
          ? '<span class="st-icn todo">' + icon('lock') + '</span>'
          : s.st === 'done' ? P.stIcn('ok') : s.st === 'warn' ? P.stIcn('warn') : '<span class="st-icn todo">' + (it.n || idx + 1) + '</span>';
        return '<button type="button" class="b-item' + (cur === it.k ? ' on' : '') + (isLocked ? ' locked' : '') + '"' +
          (isLocked ? ' disabled' : ' data-action="go-item" data-item="' + it.k + '" data-step="' + it.step + '"') + '>' +
          icn + '<span class="b-item-t"><b>' + it.l + '</b><i>' + s.m + '</i></span></button>';
      }).join('');
      return '<div class="b-grp-title">' + g.t + '</div>' + items;
    }).join('');
    return '<aside class="b-list"><div class="b-items">' + html + '</div>' + footer() + '</aside>';
  }

  function footer() {
    var st = P.state, dv = P.derive();
    var line = '', btn = '', extra = '';
    if (st.step === 'draft') {
      line = stLine('ok', '已创建，继续上传试卷');
      btn = pri('继续上传试卷', 'next-step', 'source');
    } else if (st.step === 'source') {
      line = stLine('ok', '确认题目后继续');
      btn = pri('确认题目，继续', 'next-step', 'analysis');
    } else if (st.step === 'analysis') {
      if (st.analysis === 'idle') { line = stLine('todo', '确认范围后开始'); btn = '<button class="btn primary b-pri" type="button" data-action="start-analysis">开始分析并入库</button>'; }
      else if (st.analysis === 'running') { line = stLine('todo', '分析进行中 60%'); btn = '<button class="btn primary b-pri" type="button" disabled>分析进行中…</button>'; }
      else if (st.analysis === 'done') { line = stLine('ok', '判定依据已就绪'); btn = pri('下一步：导入成绩', 'go-item', 'import', 'sheet'); }
      else { line = stLine('warn', '2 道题的入库资料未完成'); btn = '<button class="btn primary b-pri" type="button" data-action="resume-save">继续保存入库资料</button>'; }
    } else {
      if (st.imp === 'empty') {
        line = stLine('todo', '尚未上传成绩表');
        btn = '<button class="btn primary b-pri" type="button" disabled>确认导入</button>';
      } else if (st.imp === 'pending' && dv.blockers.length) {
        var b = dv.blockers[0];
        var it = b.kind === 'students' ? 'students' : 'scores';
        line = '<div class="b-line warn"><span class="st-icn warn">' + icon('triangle-alert') + '</span>' +
          '<button type="button" class="linkish" data-action="go-item" data-item="' + it + '" data-step="import">' + b.text + ' · 去处理</button></div>';
        btn = '<button class="btn primary b-pri" type="button" disabled>确认导入</button>';
      } else if (st.imp === 'pending') {
        line = '<div class="b-line"><span class="st-icn ok">' + icon('check') + '</span><span>核对完成，可以导入 · <span class="warn-note">第 16 题小问对应请核对</span></span></div>';
        btn = '<button class="btn primary b-pri" type="button" data-action="confirm-import">确认导入</button>';
      } else if (st.imp === 'ready') {
        line = stLine('ok', '核对完成：86 人 · 满分一致');
        extra = '<label class="b-cover"><input type="checkbox" data-role="overwrite"' + (P.memo('overwrite', false) ? ' checked' : '') + '> ' + DATA.imp.reimport.checkbox + '</label>';
        btn = '<button class="btn primary b-pri" type="button" data-action="confirm-import"' + (P.memo('overwrite', false) ? '' : ' disabled') + '>确认导入</button>';
      } else {
        line = stLine('ok', '已导入 · ' + DATA.imp.doneTime);
        btn = '<button class="btn b-pri" type="button" data-action="reimport">重新导入</button>';
      }
    }
    return '<div class="b-foot"><div class="b-next">下一步</div>' + line + extra + btn + '</div>';
  }
  function stLine(k, t) {
    return '<div class="b-line ' + (k === 'warn' ? 'warn' : '') + '">' +
      (k === 'ok' ? P.stIcn('ok') : k === 'warn' ? P.stIcn('warn') : '<span class="st-icn todo">' + icon('info') + '</span>') +
      '<span>' + t + '</span></div>';
  }
  function pri(label, act, step, item) {
    return '<button class="btn primary b-pri" type="button" data-action="' + act + '" data-to="' + (step || '') + '"' +
      (item ? ' data-item="' + item + '" data-step="import"' : ' data-step="' + (step || '') + '"') + '>' + label + '</button>';
  }

  /* —— 右侧面板 —— */
  function panel(title, desc, body) {
    return '<div class="b-work"><h2 class="b-h">' + title + '</h2><div class="b-desc">' + desc + '</div>' +
      '<div class="panel b-panel">' + body + '</div></div>';
  }

  function work() {
    var st = P.state;
    if (st.step === 'draft') {
      return panel('考试信息', '考试已创建，名称与册别可随时修改', '<div class="b-fields">' +
        '<label class="field-label">考试名称<input class="field-input" value="' + esc(DATA.exam.name) + '"></label>' +
        '<label class="field-label">所属教学学期<select class="field-select" data-role="memo-sel" data-key="vol"><option>八年级上册</option><option>八年级下册</option><option>九年级上册</option></select></label>' +
        '<label class="field-label">考试日期<input class="field-input" value="' + DATA.exam.date + '" disabled title="创建后不可修改"></label></div>' +
        '<div class="b-materials">本次需要准备的材料：试卷文件 · 参考答案 · 学生成绩表</div>');
    }
    if (st.step === 'source') return panel('试卷与答案', '已按题号拆分，核对题干、答案和图片归属', Shared.sourceBlock());
    if (st.step === 'analysis') {
      var inner = Shared.analysisInner();
      if (st.analysis === 'done') {
        inner = '<div class="b-an-done"><div class="b-an-left">' + inner + '</div><div class="b-an-right">' + Shared.processLog() + '</div></div>';
      } else if (st.analysis === 'blocked') {
        inner += '<div class="b-an-note caption">复用已保存的分析，无需再次调用模型</div>';
      }
      return panel('分析并入库', '逐题生成判定依据并写入题库，供训练与学情使用', inner);
    }
    var it = P.memo('bItem', 'sheet');
    if (it === 'sheet') return panel('成绩表', '上传小题得分明细，自动识别工作表与班级', Shared.sheetSection());
    if (it === 'students') return panel('学生对应', '成绩表中的每一行与名册学生对应', Shared.studentsSection());
    if (it === 'scores') return panel('题目与满分', '成绩表列与原卷题号一一对应，核对满分', scoreGroups());
    return panel('答题卡', '可选：上传后可按学生与题号查看原卷',
      '<button class="btn" type="button" data-action="noop">' + icon('image', 'small') + ' 添加答题卡</button>');
  }

  function scoreGroups() {
    var st = P.state.imp, dv = P.derive();
    if (st === 'empty') return '<div class="caption">上传成绩表后核对题目对应与满分。</div>';
    var rows = Shared.scoreRows();
    var fullTxt = st === 'pending' && dv.full19 == null ? '待确定' : dv.fullTotal + ' 分';
    var verdict = fullTxt === '待确定' ? '<span class="muted">待确定</span>'
      : dv.fullTotal === dv.seenTotal ? '<span class="ok-t">✓ 一致</span>'
      : '<span class="muted">两者不同，请核对</span>';
    var total = '<div class="b-score-total">评分依据满分合计 <b>' + fullTxt + '</b> · 表中最高分合计 <b>' + dv.seenTotal + ' 分</b> · ' + verdict + '</div>';
    var defs = [
      { t: '选择题', range: '第 1–10 题', qs: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] },
      { t: '填空题', range: '第 11–13 题', qs: [11, 12, 13] },
      { t: '解答题', range: '第 14–20 题', qs: [14, 15, 16, 17, 18, 19, 20] }
    ];
    return total + defs.map(function (g, gi) {
      var grs = rows.filter(function (r) { return g.qs.indexOf(r.q) >= 0; });
      var attn = grs.some(function (r) { return r.attention; });
      var full = grs.reduce(function (s, r) { return s + (r.full || 0); }, 0);
      var seen = grs.reduce(function (s, r) { return s + (r.seen == null ? (r.subs ? r.subs.reduce(function (x, y) { return x + y.seen; }, 0) : 0) : r.seen); }, 0);
      var open = P.memo('bGrp' + gi, attn || g.t === '解答题');
      var head = '<button type="button" class="b-g' + (open ? ' open' : '') + '" data-action="toggle" data-key="bGrp' + gi + '">' +
        icon('chevron-right', 'small') + '<b>' + g.t + '</b><span class="muted">' + g.range + ' · ' + (st === 'pending' && g.t === '解答题' && dv.full19 == null ? '满分待确定' : full + ' 分') + '</span>' +
        '<span class="b-g-st">' + (attn ? '<span class="warn-t">⚠ 需核对</span>' : '<span class="ok-t">✓</span>') +
        '<span class="muted">满分小计 ' + (st === 'pending' && g.t === '解答题' && dv.full19 == null ? '待确定' : full) + ' · 表中最高 ' + seen + '</span></span></button>';
      var tbl = open ? '<table class="tbl score-tbl"><thead><tr><th>题号</th><th>成绩表列</th><th>导入方式</th><th class="num">满分</th><th class="num">表中最高</th><th>满分依据</th></tr></thead><tbody>' +
        grs.map(function (r) { return Shared.scoreRowHtml(r, st); }).join('') + '</tbody></table>' : '';
      return '<div class="b-grp">' + head + tbl + '</div>';
    }).join('');
  }

  function render(page, proto) {
    P = proto; esc = P.esc; icon = P.icon;
    page.innerHTML =
      '<header class="page-header b-head"><h1 class="page-title">' + esc(DATA.exam.name) + '</h1>' +
      '<span class="badge">' + DATA.exam.kind + '</span>' +
      '<span class="caption nowrap">' + esc(DATA.exam.volume) + ' · ' + esc(DATA.exam.date) + '</span>' +
      '<button class="btn ghost small" type="button">编辑考试信息</button></header>' +
      '<div class="b-wrap">' + checklist() + work() + '</div>';
  }

  return { render: render };
})();
