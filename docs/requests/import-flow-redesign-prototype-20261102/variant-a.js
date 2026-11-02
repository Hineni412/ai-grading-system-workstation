/* 版式 A · 单列向导 */
window.VariantA = (function () {
  var P, esc, icon;
  /* 复刻 frontend/src/components/design-system/StepProgress.vue（水平模式）
     + ConfigStageRail.vue 的导入考试阶段定义。提示只进 title，不落文字。 */
  var STEP_DEF = [
    { k: 'draft', l: '考试草稿' },
    { k: 'source', l: '上传与拆题' },
    { k: 'analysis', l: '分析并入库' },
    { k: 'import', l: '导入成绩' }
  ];

  function stepModel(k) {
    var a = P.state.analysis, i = P.state.imp;
    if (k === 'draft') return { status: 'done', available: true, hint: '已创建' };
    if (k === 'source') return { status: 'done', available: true, hint: '来源已读取' };
    if (k === 'analysis') {
      if (a === 'done') return { status: 'done', available: true, hint: '已取得判定依据' };
      if (a === 'running' || a === 'blocked') return { status: 'in_progress', available: true, hint: '任务已提交' };
      return { status: 'todo', available: true, hint: '待提交' };
    }
    var avail = a === 'done';
    var doneImp = i === 'ready' || i === 'done';
    return { status: doneImp && avail ? 'done' : 'todo', available: avail,
      hint: doneImp ? '已导入' : avail ? '可开始' : '待分析入库完成' };
  }

  function stepBar() {
    var cur = P.state.step;
    var html = STEP_DEF.map(function (s, i) {
      var m = stepModel(s.k);
      var isCur = s.k === cur;
      var node = m.status === 'done'
        ? '<svg class="icon sp-check" aria-hidden="true"><use href="#check"></use></svg>'
        : m.status === 'in_progress' ? '<span class="step-progress__node-dot"></span>' : String(i + 1);
      return (i > 0 ? '<li class="step-progress__connector' + (stepModel(STEP_DEF[i - 1].k).status === 'done' ? ' is-done' : '') + '" aria-hidden="true"></li>' : '') +
        '<li class="step-progress__item is-' + m.status + (isCur ? ' is-current' : '') + '">' +
        '<button type="button" title="' + esc(m.hint) + '"' + (isCur ? ' aria-current="step"' : '') +
        (m.available ? ' data-step="' + s.k + '"' : ' disabled') + '>' +
        '<span class="step-progress__node" aria-hidden="true">' + node + '</span>' +
        '<span class="step-progress__label">' + s.l + '</span></button></li>';
    }).join('');
    return '<ol class="step-progress" aria-label="考试配置阶段">' + html + '</ol>';
  }

  /* —— 各步面板 —— */
  function panelDraft() {
    return '<div class="section-head"><h3>考试信息</h3><span class="desc">考试已创建，名称与册别可随时修改</span></div>' +
      '<div class="a-fields">' +
      '<label class="field-label">考试名称<input class="field-input" value="' + esc(DATA.exam.name) + '"></label>' +
      '<label class="field-label">所属教学学期<select class="field-select" data-role="memo-sel" data-key="vol"><option>八年级上册</option><option>八年级下册</option><option>九年级上册</option></select></label>' +
      '<label class="field-label">考试日期<input class="field-input" value="' + DATA.exam.date + '" disabled title="创建后不可修改"></label>' +
      '</div>' +
      '<div class="a-materials">本次需要准备的材料：<span>试卷文件</span><span>参考答案</span><span>学生成绩表</span></div>';
  }

  function panelSource() {
    return '<div class="section-head"><h3>试卷与参考答案</h3><span class="desc">已按题号拆分，核对后进入分析入库</span></div>' + Shared.sourceBlock();
  }

  function panelAnalysis() {
    var a = P.state.analysis, inner = Shared.analysisInner();
    if (a === 'done' || a === 'blocked') return inner; // 成功/异常标题即面板标题
    var h3 = a === 'idle' ? '本次分析范围' : '正在分析';
    var desc = a === 'idle' ? '逐题生成判定依据并写入题库，供训练与学情使用' : '可离开此页稍后回来';
    return '<div class="section-head"><h3>' + h3 + '</h3><span class="desc">' + desc + '</span></div>' +
      '<div style="margin-top:16px">' + inner + '</div>';
  }

  function secHead(n, title, pill, extra) {
    return '<div class="a-sec-h"><span class="a-sec-n">' + n + '</span><h3>' + title + '</h3>' +
      '<span class="head-right">' + (pill || '') + (extra || '') + '</span></div>';
  }

  function panelImport() {
    var st = P.state.imp, dv = P.derive();
    var attnN = (st === 'pending') ? (1 + (dv.full19 == null ? 1 : 0)) : 0; // 第 16 题始终为警告项
    var pillOk = '<span class="badge success">' + icon('check', 'tiny') + ' 已完成</span>';
    var pillOpt = '<span class="badge">可选</span>';
    var pillSheet = st === 'empty' ? '<span class="badge">待上传</span>' : pillOk;
    var pillStu = st === 'pending' && dv.unresolvedLeft ? '<span class="badge warning">' + icon('triangle-alert', 'tiny') + ' ' + dv.unresolvedLeft + ' 行待对应</span>' : pillOk;
    var pillScore = st === 'pending' && attnN ? '<span class="badge warning">' + icon('triangle-alert', 'tiny') + ' ' + attnN + ' 题需核对</span>' : pillOk;
    var addBtn = st === 'empty' ? '' : '<button class="btn ghost small" type="button" data-action="noop">' + icon('plus', 'tiny') + ' 添加成绩表</button>';

    var html = st === 'done' ? Shared.successBanner() : '';
    html += '<div class="a-sec" id="a-sec-sheet">' + secHead(1, '成绩表', pillSheet, addBtn) +
      '<div class="a-sec-b">' + Shared.sheetSection() + '</div></div>';
    html += '<div class="a-sec" id="a-sec-stu">' + secHead(2, '学生对应', st === 'empty' ? '' : pillStu) +
      '<div class="a-sec-b">' + (st === 'empty' ? '<div class="caption">上传成绩表后自动对应名册。</div>' : Shared.studentsSection()) + '</div></div>';
    html += '<div class="a-sec" id="a-sec-score">' + secHead(3, '题目与满分', st === 'empty' ? '' : pillScore) +
      '<div class="a-sec-b">' + (st === 'empty' ? '<div class="caption">上传成绩表后核对题目对应与满分。</div>' : scoreTable(attnN)) + '</div></div>';
    html += '<div class="a-sec">' + secHead(4, '答题卡（可选）', pillOpt) +
      '<div class="a-sec-b">' + Shared.answerCards() + '</div></div>';
    return html;
  }

  function scoreTable(attnN) {
    var st = P.state.imp;
    var rows = Shared.scoreRows();
    var filter = P.memo('qFilter', 'all');
    var attn = rows.filter(function (r) { return r.attention; });
    var rest = rows.filter(function (r) { return !r.attention; });
    var ordered = filter === 'attn' ? attn : attn.concat(rest);
    var dv = P.derive();
    var segHtml = st === 'pending' ? P.seg('qFilter', [{ v: 'attn', l: '需核对 ' + attnN }, { v: 'all', l: '全部 20' }], filter) : '';

    var body = ordered.map(function (r) { return Shared.scoreRowHtml(r, st); }).join('');

    var dvFull = st === 'pending' && dv.full19 == null ? '待确定' : dv.fullTotal;
    var verdict = dvFull === '待确定' ? '<span class="muted">待确定</span>'
      : dv.fullTotal === dv.seenTotal ? '<span class="ok-t">✓ 一致</span>'
      : '<span class="muted">两者不同，请核对</span>';
    var foot = st === 'empty' ? '' :
      '<tfoot><tr><td colspan="3">合计</td><td class="num">' + dvFull + ' / 100</td><td class="num">' + dv.seenTotal + ' / 100</td><td>' + verdict + '</td></tr></tfoot>';
    return '<div class="score-head">' + segHtml + '<span class="caption">成绩表列与原卷题号一一对应</span></div>' +
      '<table class="tbl score-tbl"><thead><tr><th>题号</th><th>成绩表列</th><th>导入方式</th><th class="num">满分</th><th class="num">表中最高</th><th>满分依据</th></tr></thead>' +
      '<tbody>' + body + '</tbody>' + foot + '</table>';
  }

  /* —— 底部操作条 —— */
  function bar() {
    var st = P.state, dv = P.derive();
    var left = '', right = '';
    var back = '<button class="btn ghost muted" type="button" data-action="back">返回</button>';
    if (st.step === 'draft') {
      left = P.stIcn('ok') + '<span>考试信息已创建 · 下一步：上传试卷与参考答案</span>';
      right = '<button class="btn primary" type="button" data-action="next-step" data-to="source">继续</button>';
    } else if (st.step === 'source') {
      left = P.stIcn('ok') + '<span>确认题干、答案和图片归属后继续</span>';
      right = back + '<button class="btn primary" type="button" data-action="next-step" data-to="analysis">确认题目，继续</button>';
    } else if (st.step === 'analysis') {
      if (st.analysis === 'idle') {
        left = '<span class="muted">范围 20 题 · 册别 ' + DATA.analysis.idle.volume + ' · ' + DATA.analysis.idle.reuse + ' 题复用题库分析</span>';
        right = back + '<button class="btn primary" type="button" data-action="start-analysis">开始分析并入库</button>';
      } else if (st.analysis === 'running') {
        left = icon('loader-circle', 'spin') + '<span class="muted">分析进行中，可离开此页稍后回来</span>';
        right = back + '<button class="btn primary" type="button" disabled>下一步：导入成绩</button>';
      } else if (st.analysis === 'done') {
        left = P.stIcn('ok') + '<span>判定依据已就绪，可以导入学生成绩</span>';
        right = back + '<button class="btn primary" type="button" data-action="next-step" data-to="import">下一步：导入成绩</button>';
      } else {
        left = P.stIcn('warn') + '<span>2 道题的入库资料未完成 · <span class="caption">复用已保存的分析，无需再次调用模型</span></span>';
        right = back + '<button class="btn primary" type="button" data-action="resume-save">继续保存入库资料</button>';
      }
    } else {
      if (st.imp === 'empty') {
        left = '<span class="muted">尚未上传成绩表</span>';
        right = back + '<button class="btn primary" type="button" disabled>确认导入</button>';
      } else if (st.imp === 'pending') {
        if (dv.blockers.length) {
          var b = dv.blockers[0];
          var to = b.kind === 'students' ? 'a-sec-stu' : 'a-sec-score';
          left = P.stIcn('warn') + '<span>' + b.text + ' · <button type="button" class="linkish" data-action="go-section" data-to="' + to + '">去处理</button></span>';
          right = back + '<button class="btn primary" type="button" disabled>确认导入</button>';
        } else {
          left = P.stIcn('ok') + '<span>核对完成，可以导入 · <span class="warn-note">第 16 题小问对应请核对</span></span>';
          right = back + '<button class="btn primary" type="button" data-action="confirm-import">确认导入</button>';
        }
      } else if (st.imp === 'ready') {
        left = P.stIcn('ok') + '<span>核对完成：86 人 · 满分合计 100 分 · 与表中最高一致</span>';
        right = '<label class="a-cover"><input type="checkbox" data-role="overwrite"' + (P.memo('overwrite', false) ? ' checked' : '') + '> ' + DATA.imp.reimport.checkbox + '</label>' +
          '<button class="btn primary" type="button" data-action="confirm-import"' + (P.memo('overwrite', false) ? '' : ' disabled') + '>确认导入</button>';
      } else {
        left = P.stIcn('ok') + '<span>已导入 · ' + DATA.imp.doneTime + '</span>';
        right = '<button class="btn" type="button" data-action="reimport">重新导入</button>';
      }
    }
    return '<div class="a-bar"><div class="a-bar-l">' + left + '</div><div class="a-bar-r">' + right + '</div></div>';
  }

  function render(page, proto) {
    P = proto; esc = P.esc; icon = P.icon;
    var panels = { draft: panelDraft, source: panelSource, analysis: panelAnalysis, import: panelImport };
    page.innerHTML =
      '<header class="page-header a-head"><h1 class="page-title">考试配置</h1>' + Shared.examChip(true) +
      '<span class="header-spacer"></span>' + stepBar() + '</header>' +
      '<main class="a-content"><div class="a-panel panel">' + panels[P.state.step]() + '</div>' + bar() + '</main>';
  }

  return { render: render };
})();
