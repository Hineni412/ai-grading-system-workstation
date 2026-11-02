/* 三个版式共用的内容片段（非布局）：考试标识、文件摘要、拆题结果、分析、
   成绩表、学生对应、题目与满分行模型、答题卡、成功横幅。 */
window.Shared = (function () {
  var P; // Proto
  function esc(s) { return P.esc(s); }
  function icon(n, c) { return P.icon(n, c); }
  function memo(k, d) { return P.memo(k, d); }

  /* —— 页头考试信息 —— */
  function examChip(withBadge) {
    return '<div class="exam-chip"><span class="exam-name" title="' + esc(DATA.exam.name) + '"><span class="exam-name-t">' + esc(DATA.exam.name) + '</span>' +
      (withBadge ? '<span class="badge">' + esc(DATA.exam.kind) + '</span>' : '') +
      '<button class="btn ghost icon-btn" type="button" title="编辑考试信息">' + icon('pen-line', 'small') + '</button></span>' +
      '<span class="exam-meta">' + esc(DATA.exam.volume) + ' · ' + esc(DATA.exam.date) + '</span></div>';
  }

  function dropzone(main, sub) {
    return '<div class="dropzone">' + icon('upload') +
      '<span class="dz-main">' + esc(main || '拖入文件或点击选择') + '</span>' +
      '<span class="dz-sub">' + esc(sub || 'XLSX、XLS、CSV · 可多选') + '</span></div>';
  }

  /* —— 试卷与答案 —— */
  function sourceBlock() {
    var replacing = memo('replacing', false);
    var html = '<div class="file-summary">' +
      '<span class="file-icn">' + icon('file-text') + '</span>' +
      '<span class="file-names"><b>' + esc(DATA.source.paper) + '</b><span class="muted"> + ' + esc(DATA.source.answer) + '</span></span>' +
      '<span class="file-meta">' + DATA.source.total + ' 题 · 答案已对应 ' + DATA.source.mapped + ' 题</span>' +
      '<button class="btn ghost" type="button" data-action="toggle" data-key="replacing">更换文件</button></div>';
    if (replacing) {
      html += '<div class="replace-zone">' +
        P.seg('fileMode', [{ v: 'one', l: '一个文件' }, { v: 'two', l: '两个文件' }], memo('fileMode', 'two')) +
        dropzone('拖入试卷或答案文件', 'DOCX、PDF · 可多选') + '</div>';
    }
    html += questionSplit();
    return html;
  }

  function questionSplit() {
    var f = memo('srcFilter', 'all');
    var qs = DATA.questions.filter(function (q) {
      if (f === 'check') return q.n === 16;
      if (f === 'error') return false;
      if (f === 'banked') return q.n === 9;
      return true;
    });
    var sel = memo('selQ', 1);
    var selQ = DATA.questions[sel - 1];
    var rows = qs.map(function (q) {
      return '<button type="button" class="qrow' + (q.n === sel ? ' on' : '') + '" data-action="select-q" data-q="' + q.n + '">' +
        '<span class="qrow-n">' + q.n + '</span><span class="qtag">' + q.type + '</span>' +
        '<span class="qrow-stem">' + esc(q.stem) + '</span><span class="qrow-ans">' + esc(q.answer.slice(0, 14)) + '</span></button>';
    }).join('');
    if (!rows) rows = '<div class="caption" style="padding:18px">没有入库异常的题目。</div>';
    var opts = selQ.opts ? '<div class="qopts">' + selQ.opts.map(function (o) { return '<div>' + esc(o) + '</div>'; }).join('') + '</div>' : '';
    var segHtml = P.seg('srcFilter', DATA.source.filters.map(function (x) { return { v: x.key, l: x.label + ' ' + x.count }; }), f);
    return '<div class="section-head" style="margin-top:20px"><h3>拆题结果</h3>' +
      '<span class="desc">对照原卷核对题号、题干、答案和图片归属</span><span class="head-right">' + segHtml + '</span></div>' +
      '<div class="qsplit"><div class="qlist">' + rows + '</div>' +
      '<div class="qdetail"><div class="qdetail-cols"><div class="qcol"><div class="qcol-h">题目</div>' +
      '<div class="doc-font qstem">' + esc(selQ.stem) + '</div>' + opts + '</div>' +
      '<div class="qcol"><div class="qcol-h">答案</div><div class="qans">' + esc(selQ.answer) + '</div></div></div>' +
      '<div class="qdetail-foot caption">第 ' + selQ.n + ' 题 · ' + selQ.type + (selQ.n === 9 ? ' · 题库已有' : '') + '</div></div></div>';
  }

  /* —— 分析入库 —— */
  function analysisInner(layout) {
    var a = P.state.analysis, an = DATA.analysis;
    if (a === 'idle') {
      return '<div class="an-scope"><span>范围 ' + an.idle.scope + ' 题</span>' +
        '<label class="caption">册别 <select class="field-select" data-role="memo-sel" data-key="vol"><option>' + an.idle.volume + '</option><option>八年级下册</option><option>九年级上册</option></select></label>' +
        '<span class="badge accent">' + an.idle.reuse + ' 题复用题库分析</span></div>' +
        '<div class="cost-note">' + icon('info', 'small') + ' ' + esc(an.idle.note) + '</div>';
    }
    if (a === 'running') {
      return '<div class="an-run">' + icon('loader-circle', 'spin') +
        '<b>正在分析题目 ' + an.running.done + '/' + an.running.total + '</b>' +
        '<span class="num muted">' + an.running.pct + '%</span>' +
        '<button class="btn ghost" type="button" data-action="cancel-analysis">取消任务</button></div>' +
        '<div class="progress"><i style="width:' + an.running.pct + '%"></i></div>' +
        '<div class="an-stages"><span class="on">分析题目</span><i></i><span>保存入库资料</span></div>' +
        '<div class="caption">' + esc(an.running.detail) + '</div>';
    }
    if (a === 'done') {
      return '<div class="an-done">' + P.stIcn('ok') +
        '<div><div class="an-done-t">20 道题已分析并入库</div><div class="muted">判定依据已生成</div></div></div>' +
        metrics();
    }
    return '<div class="an-blocked"><span class="st-icn warn">' + icon('triangle-alert') + '</span>' +
      '<div><b>2 道题的入库资料未完成</b><div class="caption">分析已完成，保存入库资料时部分题目未成功</div></div></div>' +
      '<div class="an-counts">' +
      '<div><span>题目记录</span><b>' + an.blocked.records + '</b></div>' +
      '<div><span>题型标签已保存</span><b class="warn-t">' + an.blocked.tags + '</b></div>' +
      '<div><span>判定资料已保存</span><b class="warn-t">' + an.blocked.materials + '</b></div></div>' +
      '<div class="an-chips">未完成：' + an.blocked.problems.map(function (q) {
        return '<button type="button" class="qchip" data-action="noop">' + q + '</button>';
      }).join('') + '</div>';
  }

  function metrics() {
    var d = DATA.analysis.done;
    return '<div class="metrics">' +
      '<div class="metric"><b>' + d.passed + '</b><span>分析通过</span></div>' +
      '<div class="metric"><b>' + d.stored + '</b><span>已入库</span></div>' +
      '<div class="metric"><b>' + d.reused + '</b><span>复用分析</span></div>' +
      '<div class="metric"><b>' + d.pending + '</b><span>需处理</span></div></div>';
  }

  function processLog() {
    return '<div class="plog"><div class="plog-h">处理记录</div>' +
      plogRow('分析题目', '20 题通过') + plogRow('保存入库资料', '资料已完整保存') + plogRow('整理题型', '新增 0 类') + '</div>';
  }
  function plogRow(t, d) {
    return '<div class="plog-row"><span class="st-icn ok">' + icon('check') + '</span><span class="plog-t">' + t + '</span><span class="plog-d muted">' + d + '</span></div>';
  }

  /* —— 成绩表 —— */
  function sheetSection(withHead) {
    if (P.state.imp === 'empty') {
      return dropzone('拖入成绩表文件或点击选择', 'XLSX、XLS、CSV · 可多选');
    }
    var open = memo('ignoredOpen', false);
    var html = '<div class="sheet-file">' +
      '<input type="checkbox" checked data-role="memo-check" data-key="sheet0">' +
      '<span class="file-icn sheet">' + icon('file-spreadsheet') + '</span>' +
      '<span class="file-names"><b>' + esc(DATA.scoreFile.name) + '</b></span>' +
      '<span class="file-meta muted">1 张工作表</span>' +
      '<button class="btn ghost small muted" type="button" data-action="noop">移除</button></div>' +
      '<div class="sheet-row">' +
      '<input type="checkbox" checked data-role="memo-check" data-key="sheet1">' +
      '<span class="sheet-name">数学</span><span class="badge">小题得分明细</span>' +
      '<span class="muted">91 行</span><span class="muted">全部班级 · 按表内班级</span>' +
      '<button class="btn small" type="button" data-action="noop">校正表格</button></div>' +
      '<div class="issue-chips"><button type="button" class="issue-chip warn" data-action="toggle" data-key="ignoredOpen">' +
      icon('triangle-alert', 'tiny') + ' 已忽略的辅助列 1 项 ' + icon(open ? 'chevron-up' : 'chevron-down', 'tiny') + '</button>' +
      (open ? '<span class="issue-detail">列「排名」不参与导入</span>' : '') + '</div>';
    return html;
  }

  /* —— 学生对应 —— */
  function studentsSection() {
    var dv = P.derive();
    var pending = P.state.imp === 'pending';
    var matched = P.state.imp === 'pending' ? 84 : 86;
    var html = '<div class="stu-stats">' +
      '<span>有成绩 <b>' + matched + '</b></span>' +
      '<span>待对应 <b class="' + (dv.unresolvedLeft ? 'warn-t' : '') + '">' + (pending ? dv.unresolvedLeft : 0) + '</b></span>' +
      '<span>无有效成绩 <b>' + DATA.imp.noScore.length + '</b></span></div>';
    if (pending) html += unresolvedTable(dv);
    if (P.state.imp === 'ready') html += reimportTable();
    var handled = handledCount();
    var cols = (handled ? collapse('handledOpen', '已手动处理 ' + handled + ' 行 · 可撤销', handledBody()) : '') +
      collapse('noScoreOpen', '无有效成绩 5 人 · 查看名单', noScoreBody());
    html += '<div class="stu-collapses">' + cols + '</div>';
    return html;
  }

  function unresolvedTable(dv) {
    var rows = DATA.imp.unresolved.map(function (r, i) {
      if (P.state.memo['stu' + i]) return '';
      var ctl;
      if (P.state.memo.pickOpen === String(i)) {
        var list = r.candidates.length ? r.candidates : DATA.roster.slice(0, 5).map(function (s) {
          return { name: s.name, cls: s.cls, sid: s.sid };
        });
        ctl = '<div class="fake-drop"><div class="fd-search">' + icon('search', 'tiny') + '<input placeholder="搜索姓名或学号…"></div>' +
          list.map(function (c) {
            return '<button type="button" class="fd-item" data-action="choose-candidate" data-row="' + i + '" data-name="' + esc(c.name + '（' + c.cls + ' ' + c.sid + '）') + '">' +
              esc(c.name) + '<span class="muted"> ' + esc(c.cls) + ' ' + esc(c.sid) + '</span></button>';
          }).join('') + '</div>';
      } else {
        ctl = '<button type="button" class="field-select fake-sel" data-action="pick-student" data-row="' + i + '">' +
          (r.candidates.length ? '请选择学生' : '搜索名册对应学生') + icon('chevron-down', 'tiny') + '</button>';
      }
      return '<tr><td>' + esc(r.label) + '</td><td class="nowrap muted">' + esc(r.src) + '</td>' +
        '<td class="pick-cell">' + ctl + '</td>' +
        '<td class="nowrap"><button class="btn ghost small muted" type="button" data-action="skip-row" data-row="' + i + '">跳过此行</button></td></tr>';
    }).join('');
    if (!rows) return '';
    return '<table class="tbl stu-tbl"><thead><tr><th>表中学生</th><th>来源</th><th>对应到名册</th><th></th></tr></thead><tbody>' + rows + '</tbody></table>';
  }

  function handledCount() {
    var n = 0; DATA.imp.unresolved.forEach(function (r, i) { if (P.state.memo['stu' + i]) n++; });
    return n;
  }
  function handledBody() {
    var items = DATA.imp.unresolved.map(function (r, i) {
      var v = P.state.memo['stu' + i];
      return v ? '<div class="mini-row">' + esc(r.label.split(' · ')[0]) + ' → ' + esc(v) + ' <button class="linkish" data-action="unresolve" data-row="' + i + '">撤销</button></div>' : '';
    }).join('');
    return items || '<div class="caption">还没有手动处理的行。</div>';
  }
  function noScoreBody() {
    return DATA.imp.noScore.map(function (s) {
      return '<div class="mini-row"><span>' + esc(s.name) + '（' + esc(s.cls) + '）</span><span class="badge">' + esc(s.reason) + '</span></div>';
    }).join('');
  }

  function collapse(key, label, body) {
    var open = memo(key, false);
    return '<div class="coll"><button type="button" class="collapse-head' + (open ? ' open' : '') + '" data-action="toggle" data-key="' + key + '">' +
      icon('chevron-right', 'small') + label + '</button>' +
      (open ? '<div class="collapse-body">' + body + '</div>' : '') + '</div>';
  }

  function reimportTable() {
    return '<div class="reimport"><div class="caption" style="margin:8px 0 4px">重新导入的变化 ' + DATA.imp.reimport.changes.length + ' 条</div>' +
      '<table class="tbl"><thead><tr><th>学生</th><th>题目</th><th class="num">上次</th><th class="num">本次</th><th></th></tr></thead><tbody>' +
      DATA.imp.reimport.changes.map(function (c) {
        return '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.q) + '</td><td class="num">' + c.from + '</td><td class="num"><b>' + c.to + '</b></td>' +
          '<td>' + (c.tag ? '<span class="badge warning">' + esc(c.tag) + '</span>' : '') + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* —— 题目与满分：行模型 —— */
  function scoreRows() {
    var dv = P.derive(), pending = P.state.imp === 'pending';
    return DATA.questions.map(function (q) {
      var r = { q: q.n, type: q.type, cols: String(q.n), mode: '按整题', basis: '原卷分值', attention: null, subs: null };
      r.full = DATA.scoreMap.full[q.n];
      r.seen = DATA.scoreMap.seen[q.n];
      if (q.n === 14) {
        r.cols = '14(1)–14(3)'; r.mode = '按小问'; r.seen = null;
        r.subs = DATA.scoreMap.cols[14].map(function (c, i) {
          return { q: '14(' + (i + 1) + ')', cols: c, mode: '按小问', full: 4, seen: DATA.scoreMap.seenSub14[i], basis: '原卷分值' };
        });
      }
      if (q.n === 16) {
        var m16 = P.state.memo.q16mode || 'sub';
        if (m16 === 'sub') {
          r.cols = '16、16(1)–16(4)'; r.seen = null; r.mode = '按小问';
          r.subs = DATA.scoreMap.cols[16].slice(1).map(function (c, i) {
            return { q: '16(' + (i + 1) + ')', cols: c, mode: '按小问', full: DATA.scoreMap.sub16full[i], seen: DATA.scoreMap.sub16seen[i], basis: '原卷分值' };
          });
        } else {
          r.cols = '16(1)–16(4) 合计'; r.seen = DATA.scoreMap.seen16Whole; r.mode = '按整题';
        }
        // 警告而非阻断：默认按小问，确认前可改选整题
        if (pending) r.attention = '小问数与得分列一致，默认按小问导入；如需整题给分请在确认前改选「整题」';
      }
      if (q.n === 19) {
        r.seen = DATA.scoreMap.seen19;
        if (pending && dv.full19 == null) { r.full = null; r.basis = '原卷未标注，请填写'; r.attention = '满分待填写'; }
        else r.full = dv.full19 != null ? dv.full19 : DATA.scoreMap.full[19];
      }
      return r;
    });
  }

  /* 题目与满分行（A 的紧凑表、B 的分组表共用行内标记） */
  function scoreRowHtml(r, st) {
    var cls = r.attention ? ' class="attn"' : '';
    var mode = r.mode;
    if (r.q === 16 && st === 'pending') {
      var m16 = P.state.memo.q16mode || 'sub';
      mode = '<span class="segmented">' +
        '<button type="button" data-action="q16mode" data-val="sub"' + (m16 === 'sub' ? ' class="on"' : '') + '>按小问</button>' +
        '<button type="button" data-action="q16mode" data-val="whole"' + (m16 === 'whole' ? ' class="on"' : '') + '>按整题</button></span>';
    }
    var full = r.q === 19 && st === 'pending' && r.full == null
      ? '<input class="field-input full-inp" data-role="full19" placeholder="填写">'
      : (r.full == null ? '—' : r.full);
    var basis = r.attention === '满分待填写'
      ? '<span class="attn-msg">' + r.basis + '</span>'
      : (r.attention ? '<span class="attn-msg">' + r.attention + '</span>' : '<span class="muted">' + r.basis + '</span>');
    var tr = '<tr' + cls + '><td><b>' + r.q + '</b></td><td class="nowrap muted">' + r.cols + '</td><td>' + mode + '</td>' +
      '<td class="num">' + full + '</td><td class="num">' + (r.seen == null ? '—' : r.seen) + '</td><td class="basis">' + basis + '</td></tr>';
    if (r.subs) {
      tr += r.subs.map(function (s) {
        return '<tr class="subrow"><td>' + s.q + '</td><td class="nowrap muted">' + s.cols + '</td><td class="muted">' + s.mode + '</td>' +
          '<td class="num">' + s.full + '</td><td class="num">' + s.seen + '</td><td class="basis muted">' + s.basis + '</td></tr>';
      }).join('');
    }
    return tr;
  }

  /* —— 答题卡 —— */
  function answerCards() {
    var open = memo('cardsOpen', false);
    return '<div class="ans-cards"><button type="button" class="collapse-head' + (open ? ' open' : '') + '" data-action="toggle" data-key="cardsOpen">' +
      icon('chevron-right', 'small') + '答题卡 · 可选：上传后可按学生与题号查看原卷</button>' +
      (open ? '<div class="collapse-body"><button class="btn small" type="button" data-action="noop">' + icon('image', 'small') + ' 添加答题卡</button></div>' : '') + '</div>';
  }

  function successBanner() {
    return '<div class="success-banner"><span class="st-icn ok">' + icon('check') + '</span>' +
      '<span>' + esc(DATA.imp.doneText) + '</span>' +
      '<span class="sb-links"><a href="#" onclick="return false">去成绩中心查看 →</a><a href="#" onclick="return false">去学情总览 →</a></span></div>';
  }

  return {
    init: function (proto) { P = proto; },
    examChip: examChip, dropzone: dropzone, sourceBlock: sourceBlock,
    analysisInner: analysisInner, metrics: metrics, processLog: processLog,
    sheetSection: sheetSection, studentsSection: studentsSection, reimportTable: reimportTable,
    scoreRows: scoreRows, scoreRowHtml: scoreRowHtml, answerCards: answerCards, successBanner: successBanner, collapse: collapse
  };
})();
Shared.init(Proto);
