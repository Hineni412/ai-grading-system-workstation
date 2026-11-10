// tabs-teach.js — 课堂讲评 / 试卷评价 (synthetic mocks).
window.PROTO = window.PROTO || {};
(function () {
  var P = window.PROTO, D = P.data, h = P.h;
  P.tabs = P.tabs || {};

  var STEP_TEXTS = [
    '先读题，圈出条件与所求；板书时按步骤编号，便于对照判定点。',
    '展示第一种解法，边讲边标出关键变形；请学生说出每一步的依据。',
    '对比典型错解：错在哪一步、为什么错；给出正确做法的检查清单。',
  ];

  P.tabs.lesson = function () {
    var u = P.ui.lesson;
    var bar = '<div class="toolbar"><span class="subnav-lab">班级</span>' + h.clsSeg('lesson')
      + h.seg('order', ['按章', '卷面顺序'], u.order, 'seg')
      + '<button class="btn ghost" data-act="toast" data-msg="原型演示：素材栏">素材栏</button>'
      + '<button class="btn ghost" data-act="toast" data-msg="原型演示：编辑文字">编辑文字</button>'
      + '<span class="sp"></span><span class="meta-t">已保存 21:28</span>'
      + '<button class="btn" disabled>保存</button>'
      + '<button class="btn ghost" data-act="toast" data-msg="原型演示：全屏预览">' + h.ic('eye') + '全屏预览</button>'
      + '<button class="btn" data-act="toast" data-msg="原型演示：导出 HTML 课件">' + h.ic('download') + '导出 HTML 课件</button></div>';
    if (u.cls === '2班') {
      return bar + '<div class="rcard"><div class="empty-lesson"><h2>把这次考试组织成一堂讲评课</h2>'
        + '<p>按得分率分档题卡，逐步编排讲解与错因卡，课堂逐步揭晓，可导出单文件 HTML。</p>'
        + '<p class="fine">起草、保存、课堂预览和 HTML 导出都不调用 AI。</p>'
        + '<button class="btn primary" data-act="toast" data-msg="原型演示：起草本范围讲评">起草本范围讲评</button></div></div>';
    }
    var sel = u.sel < D.LESSON.length ? u.sel : 0, L = D.LESSON[sel], qq = D.q(L.id), det = D.diagDetail(qq);
    var groups = [['精讲', 'j'], ['略讲', 'l'], ['不讲', 'n']];
    var outline = groups.map(function (g) {
      var rows = D.LESSON.map(function (x, i) { return { x: x, i: i }; }).filter(function (r) { return r.x.tier === g[1]; });
      return '<div class="lgroup">' + g[0] + ' · ' + rows.length + ' 题</div>' + rows.map(function (r) {
        return '<button class="lrow' + (r.i === sel ? ' sel' : '') + '" data-act="lesel" data-i="' + r.i + '"><span class="qid">第 ' + r.x.id + ' 题</span><span class="rate">' + r.x.rate + '%</span><span class="tier ' + r.x.tier + '">' + r.x.tname + '</span></button>';
      }).join('');
    }).join('');
    var steps = STEP_TEXTS.map(function (t, i) {
      var shown = u.rev[i];
      return '<div class="lstep"><span class="no">' + (i + 1) + '</span><span>' + (shown ? t : '<button class="reveal" data-act="reveal" data-i="' + i + '">点击揭晓</button>') + '</span></div>';
    }).join('');
    return bar
      + '<div class="rcard" style="margin-bottom:12px"><div class="rcard-b" style="padding:8px 4px"><div class="lesson">'
      + '<div class="rcard"><div class="rcard-h"><h2 style="font-size:14px">讲评大纲</h2><span class="meta">18 题卡 · 已安排 9 道</span></div><div>' + outline + '</div></div>'
      + '<div class="slide"><h3>第 ' + qq.id + ' 题 · ' + qq.type + ' <span class="dim" style="font-size:13px;font-weight:400">得分率 ' + L.rate + '%</span></h3>'
      + '<div class="qstem w85"></div><div class="qstem w60"></div><div class="qstem w70"></div><div class="qstem w45"></div>'
      + steps
      + '<div class="errcard"><b>典型错解 · ' + det.misses[0].cnt * 3 + ' 人</b>　' + det.misses[0].text + '；' + det.misses[1].text + '。</div></div>'
      + '<div class="rcard"><div class="rcard-h"><h2 style="font-size:14px">素材栏</h2></div><div class="rcard-b"><div class="asset-row">'
      + det.misses.map(function (m) { return '<div class="err-mini"><span>' + m.text + '</span><span class="cnt num">' + m.cnt + ' 人</span></div>'; }).join('')
      + '<div class="asset">原卷片段</div><div class="asset">原卷片段</div><div class="asset">原卷片段</div>'
      + '</div></div></div></div></div></div>';
  };

  function dots(n) { var s = ''; for (var i = 0; i < 4; i++) s += '<i class="' + (i < n ? 'on' : '') + '"></i>'; return s; }
  function peRow(r) {
    return '<div class="pe-row"><span class="qn">' + r[0] + '</span><span class="qt">' + r[1] + '</span><span class="why">' + r[2] + '</span><span class="rt num">' + r[3] + '%</span><span class="dots">' + dots(r[4]) + '</span></div>';
  }

  P.tabs.paper = function (withChip) {
    var bar = '<div class="toolbar"><span class="subnav-lab">班级</span>' + h.clsSeg('paper')
      + (withChip ? '<span class="chip">当前考试：' + D.EXAM + h.nb(2) + '</span>' : '')
      + '<span class="meta-t">仅题卡和表格的得分率按本班，其余按全场</span>'
      + (P.state.notes ? h.ghost(2) : '') + '<span class="sp"></span></div>';
    return bar
      + '<div class="pe-hero"><div class="big num">需关注 2 项<small>　其余检查项正常</small></div><div class="check-chips">'
      + '<span class="ck ok">题间独立（未发现）</span><span class="ck warn">易错暴露（需关注）</span><span class="ck warn">选题效率（需关注）</span></div></div>'
      + '<div class="pe-grid">'
      + '<div class="rcard"><div class="rcard-h"><h2 style="font-size:14px">可能要改的题 · 3 题</h2></div><div class="rcard-b">' + D.PE_BAD.map(peRow).join('') + '</div></div>'
      + '<div class="rcard"><div class="rcard-h"><h2 style="font-size:14px">值得保留的题 · 4 题</h2></div><div class="rcard-b">' + D.PE_KEEP.map(peRow).join('') + '</div></div>'
      + '</div>'
      + '<div class="rcard"><div class="rcard-h"><h2 style="font-size:14px">逐题</h2><span class="meta">得分率 · 区分度 · 预估难度</span></div><div class="rcard-b"><table class="pe-t"><thead><tr><th>题号</th><th>题型</th><th class="num">得分率</th><th class="num">区分度</th><th class="num">预估难度</th></tr></thead><tbody>'
      + D.PE_TAB.map(function (qq) {
        var diff = Math.max(1, Math.min(5, Math.round((100 - qq.rate) / 11)));
        return '<tr><td class="qn">第 ' + qq.id + ' 题</td><td>' + qq.type + '</td><td class="num">' + qq.rate + '%</td><td class="num">' + qq.disc + '</td><td class="num">' + D.DIFF_NAME[diff] + '</td></tr>';
      }).join('') + '</tbody></table></div></div>'
      + '<details class="caliber"><summary>计算口径</summary><p>本页依据本场学生作答，反映这批学生做这张卷的情况，不等于题目的绝对难度。</p></details>';
  };
})();
