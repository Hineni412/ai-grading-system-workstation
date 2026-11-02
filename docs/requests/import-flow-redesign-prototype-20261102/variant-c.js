/* 版式 C · 总览核对板 */
window.VariantC = (function () {
  var P, esc, icon;

  function cardInfo(k) {
    var a = P.state.analysis, i = P.state.imp;
    if (k === 'draft') return { v: '已创建', c: DATA.exam.date + ' · ' + DATA.exam.volume, st: 'done' };
    if (k === 'source') return { v: '20 题', c: '答案已对应 20 题', st: 'done' };
    if (k === 'analysis') {
      if (a === 'done') return { v: '20/20', c: '已入库 · 复用 1 题', st: 'done' };
      if (a === 'running') return { v: '12/20', c: '分析进行中 60%', st: 'run' };
      if (a === 'blocked') return { v: '2 题', c: '入库资料未完成', st: 'warn' };
      return { v: '未开始', c: '范围 20 题', st: 'todo' };
    }
    if (a !== 'done') return { v: '—', c: '待分析入库完成', st: 'locked' };
    if (i === 'done') return { v: '86 人', c: '已导入 · 11-02', st: 'done' };
    if (i === 'ready') return { v: '86 人', c: '上次导入 11-01 22:28 · 本次待确认', st: 'done' };
    if (i === 'pending') return { v: '待确认', c: '有待处理项', st: 'warn' };
    return { v: '待上传', c: '需要成绩表', st: 'todo' };
  }

  var CARDS = [
    { k: 'draft', l: '1 考试信息' },
    { k: 'source', l: '2 试卷与答案' },
    { k: 'analysis', l: '3 分析入库' },
    { k: 'import', l: '4 导入成绩' }
  ];

  function cards() {
    return '<div class="c-cards">' + CARDS.map(function (c, idx) {
      var info = cardInfo(c.k);
      var cur = P.state.step === c.k;
      var icn = info.st === 'done' ? P.stIcn('ok')
        : info.st === 'warn' ? P.stIcn('warn')
        : info.st === 'locked' ? '<span class="st-icn todo">' + icon('lock') + '</span>'
        : info.st === 'run' ? '<span class="st-icn run">' + icon('loader-circle', 'spin') + '</span>'
        : '<span class="st-icn todo">' + (idx + 1) + '</span>';
      return '<button type="button" class="c-card' + (cur ? ' cur' : '') + (info.st === 'todo' || info.st === 'locked' ? ' muted-card' : '') + '"' +
        (info.st === 'locked' ? ' disabled' : ' data-step="' + c.k + '"') + '>' +
        '<span class="c-card-t">' + c.l + icn + '</span>' +
        '<span class="c-card-v">' + info.v + '</span>' +
        '<span class="c-card-c">' + info.c + '</span></button>';
    }).join('') + '</div>';
  }

  /* —— 各步内容 —— */
  function contentDraft() {
    return '<div class="panel c-panel"><div class="section-head"><h3>考试信息</h3><span class="desc">考试已创建，名称与册别可随时修改</span>' +
      '<span class="head-right"><button class="btn primary" type="button" data-action="next-step" data-to="source">继续：上传试卷与参考答案</button></span></div>' +
      '<div class="c-fields" style="margin-top:18px">' +
      '<label class="field-label">考试名称<input class="field-input" value="' + esc(DATA.exam.name) + '"></label>' +
      '<label class="field-label">所属教学学期<select class="field-select" data-role="memo-sel" data-key="vol"><option>八年级上册</option><option>八年级下册</option><option>九年级上册</option></select></label>' +
      '<label class="field-label">考试日期<input class="field-input" value="' + DATA.exam.date + '" disabled></label></div>' +
      '<div class="caption" style="margin-top:16px">本次需要准备的材料：试卷文件 · 参考答案 · 学生成绩表</div></div>';
  }

  function contentSource() {
    return '<div class="panel c-panel"><div class="section-head"><h3>试卷与答案</h3><span class="desc">已按题号拆分，核对题干、答案和图片归属</span>' +
      '<span class="head-right"><button class="btn primary" type="button" data-action="next-step" data-to="analysis">确认题目，继续</button></span></div>' +
      '<div style="margin-top:16px">' + Shared.sourceBlock() + '</div></div>';
  }

  function contentAnalysis() {
    var a = P.state.analysis;
    var btn = a === 'idle' ? '<button class="btn primary" type="button" data-action="start-analysis">开始分析并入库</button>'
      : a === 'done' ? '<button class="btn primary" type="button" data-action="next-step" data-to="import">下一步：导入成绩</button>'
      : a === 'blocked' ? '<button class="btn primary" type="button" data-action="resume-save">继续保存入库资料</button>'
      : '<button class="btn primary" type="button" disabled>分析进行中…</button>';
    var inner = Shared.analysisInner();
    var board = a === 'done'
      ? '<div class="c-board-cols"><div class="c-board-l">' + inner + '</div><div class="c-board-r">' + Shared.processLog() + '</div></div>'
      : inner;
    return '<div class="panel c-panel c-board">' + board +
      '<div class="c-board-foot">' + (a === 'blocked' ? '<span class="caption">复用已保存的分析，无需再次调用模型</span>' : '') + btn + '</div></div>';
  }

  function tile(status, title, big, caps, tab) {
    return '<div class="c-tile ' + status + '">' +
      '<div class="c-tile-t"><span>' + title + '</span>' +
      (status === 'ok' ? P.stIcn('ok') : status === 'warn' ? P.stIcn('warn') : status === 'bad' ? P.stIcn('bad') : '<span class="st-icn todo">' + icon('info') + '</span>') + '</div>' +
      '<div class="c-tile-v">' + big + '</div>' +
      '<div class="c-tile-c">' + caps + '</div>' +
      '<button type="button" class="linkish c-tile-link" data-action="go-tab" data-tab="' + tab + '">查看 ›</button></div>';
  }

  function verdictRow() {
    var st = P.state.imp, dv = P.derive();
    if (st === 'empty') {
      return tile('warn', '成绩表', '待上传', '需要小题得分明细', 'sheet') +
        tile('todo', '学生', '—', '上传成绩表后对应名册', 'students') +
        tile('todo', '满分', '—', '上传成绩表后核对', 'scores') +
        tile('todo', '写入方式', '首次导入', '写入新成绩，不覆盖', 'sheet');
    }
    var sheetT = tile('ok', '成绩表', '1 份', '数学 · 91 行 · 1 列已忽略', 'sheet');
    var stuT = st === 'pending' && dv.unresolvedLeft
      ? tile('warn', '学生', dv.unresolvedLeft + ' 行待对应', '有成绩 ' + (84 + (2 - dv.unresolvedLeft)) + ' · 无有效成绩 5', 'students')
      : tile('ok', '学生', (st === 'pending' ? 86 : 86) + ' 人', '无有效成绩 5 人（缺考、未扫等）', 'students');
    var scoreT;
    if (st === 'pending' && dv.full19 == null) scoreT = tile('warn', '满分', '待确定', '表中最高合计 ' + dv.seenTotal, 'scores');
    else if (dv.fullTotal === dv.seenTotal) scoreT = tile('ok', '满分', dv.fullTotal + ' 分', '评分依据合计 = 表中最高合计 ' + dv.seenTotal, 'scores');
    else scoreT = tile('warn', '满分', dv.fullTotal + ' 分', '两者不同，请核对（表中最高 ' + dv.seenTotal + '）', 'scores');
    var writeT = st === 'ready'
      ? '<div class="c-tile warn"><div class="c-tile-t"><span>写入方式</span>' + P.stIcn('warn') + '</div>' +
        '<div class="c-tile-v">重新导入</div><div class="c-tile-c">替换上次 86 人 · 11-01 22:28</div>' +
        '<label class="c-cover"><input type="checkbox" data-role="overwrite"' + (P.memo('overwrite', false) ? ' checked' : '') + '> ' + DATA.imp.reimport.checkbox + '</label></div>'
      : tile('ok', '写入方式', '首次导入', '写入新成绩，不覆盖已有', 'sheet');
    return sheetT + stuT + scoreT + writeT;
  }

  function confirmArea() {
    var st = P.state.imp, dv = P.derive();
    if (st === 'done') return '';
    var reason = '', btn;
    if (st === 'empty') { reason = '尚未上传成绩表'; btn = ' disabled'; }
    else if (st === 'pending' && dv.blockers.length) { reason = dv.blockers[0].text; btn = ' disabled'; }
    else if (st === 'ready' && !P.memo('overwrite', false)) { reason = '需勾选覆盖上次导入的 86 名学生成绩'; btn = ' disabled'; }
    else { reason = '<span class="ok-t">核对完成，可以导入</span> <span class="warn-note">· 第 16 题小问对应请核对</span>'; btn = ''; }
    return '<div class="c-confirm"><span class="c-reason' + (btn ? ' warn-t' : '') + '">' + reason + '</span>' +
      '<button class="btn primary" type="button" data-action="confirm-import"' + btn + '>确认导入</button></div>';
  }

  var TABS = [['sheet', '成绩表'], ['students', '学生对应'], ['scores', '题目与满分'], ['diff', '重新导入变化'], ['cards', '答题卡']];

  function tabs() {
    var st = P.state.imp, dv = P.derive();
    var cur = P.memo('cTab', 'sheet');
    var list = TABS.filter(function (t) { return t[0] !== 'diff' || st === 'ready'; });
    if (!list.some(function (t) { return t[0] === cur; })) cur = 'sheet';
    var html = '<div class="c-tabs">' + list.map(function (t) {
      var badge = '';
      if (t[0] === 'students' && st === 'pending' && dv.unresolvedLeft) badge = '<span class="c-badge warn">' + dv.unresolvedLeft + '</span>';
      if (t[0] === 'scores' && st === 'pending') badge = '<span class="c-badge warn">' + (1 + (dv.full19 == null ? 1 : 0)) + '</span>';
      if (t[0] === 'diff') badge = '<span class="c-badge">3</span>';
      return '<button type="button" class="c-tab' + (cur === t[0] ? ' on' : '') + '" data-action="go-tab" data-tab="' + t[0] + '">' + t[1] + badge + '</button>';
    }).join('') + '</div>';
    return html + '<div class="panel c-tab-panel">' + tabBody(cur) + '</div>';
  }

  function tabBody(tab) {
    var st = P.state.imp;
    if (tab === 'sheet') return Shared.sheetSection();
    if (tab === 'students') return st === 'empty' ? '<div class="caption">上传成绩表后自动对应名册。</div>' : Shared.studentsSection();
    if (tab === 'scores') return st === 'empty' ? '<div class="caption">上传成绩表后核对题目对应与满分。</div>' : scoreGrid();
    if (tab === 'diff') return st === 'ready' || st === 'done' ? Shared.reimportTable() : '<div class="caption">首次导入，没有历史成绩可对比。</div>';
    return Shared.answerCards();
  }

  function scoreGrid() {
    var st = P.state.imp, dv = P.derive();
    var rows = Shared.scoreRows();
    var open = P.memo('cCell', null);
    var fullTxt = st === 'pending' && dv.full19 == null ? '待确定' : dv.fullTotal + ' 分';
    var verdict = fullTxt === '待确定' ? '<span class="muted">待确定</span>'
      : dv.fullTotal === dv.seenTotal ? '<span class="ok-t">✓ 一致</span>'
      : '<span class="muted">两者不同，请核对</span>';
    var total = '<div class="b-score-total">评分依据满分合计 <b>' + fullTxt + '</b> · 表中最高分合计 <b>' + dv.seenTotal + ' 分</b> · ' + verdict + '</div>';
    var html = total + '<div class="c-grid">';
    for (var i = 0; i < rows.length; i += 10) {
      var slice = rows.slice(i, i + 10);
      html += '<div class="c-grid-row">' + slice.map(function (r) {
        var full = r.full == null ? '待填' : r.full;
        var seen = r.seen == null && r.subs ? r.subs.reduce(function (s, x) { return s + x.seen; }, 0) : r.seen;
        return '<button type="button" class="c-cell' + (r.attention ? ' attn' : '') + (open === r.q ? ' on' : '') + '" data-action="toggle-cell" data-q="' + r.q + '">' +
          '<span class="c-cell-q">第 ' + r.q + ' 题</span><span class="c-cell-f">' + full + '</span>' +
          '<span class="c-cell-s">表中最高 ' + (seen == null ? '—' : seen) + '</span></button>';
      }).join('') + '</div>';
      var sel = slice.filter(function (r) { return r.q === open; })[0];
      if (sel) {
        html += '<div class="c-cell-detail"><div class="c-cell-detail-h">第 ' + sel.q + ' 题 · ' + sel.type + '</div>' +
          '<table class="tbl score-tbl"><thead><tr><th>题号</th><th>成绩表列</th><th>导入方式</th><th class="num">满分</th><th class="num">表中最高</th><th>满分依据</th></tr></thead><tbody>' +
          Shared.scoreRowHtml(sel, st) + '</tbody></table></div>';
      }
    }
    return html + '</div>';
  }

  function contentImport() {
    var st = P.state.imp;
    var top = st === 'done'
      ? '<div class="c-done-gap">' + Shared.successBanner() + '</div>'
      : '<div class="c-verdict-h"><h3>核对结论</h3>' + confirmArea() + '</div><div class="c-tiles">' + verdictRow() + '</div>';
    return top + tabs();
  }

  function render(page, proto) {
    P = proto; esc = P.esc; icon = P.icon;
    var contents = { draft: contentDraft, source: contentSource, analysis: contentAnalysis, import: contentImport };
    page.innerHTML =
      '<header class="page-header"><h1 class="page-title">考试配置</h1>' + Shared.examChip() +
      '<span class="header-spacer"></span><span class="badge">' + DATA.exam.kind + '</span></header>' +
      '<main class="c-content">' + cards() + contents[P.state.step]() + '</main>';
  }

  return { render: render };
})();
