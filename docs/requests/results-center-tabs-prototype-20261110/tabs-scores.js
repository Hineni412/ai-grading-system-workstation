// tabs-scores.js — 成绩总览 / 成绩明细 / 试题诊断 / 错因分析 (synthetic mocks).
window.PROTO = window.PROTO || {};
(function () {
  var P = window.PROTO, D = P.data;
  function ic(id) { return '<svg class="icon"><use href="#' + id + '"></use></svg>'; }
  P.h = {
    ic: ic,
    nb: function (n) { return P.state && P.state.notes ? '<i class="nbadge">' + n + '</i>' : ''; },
    seg: function (scope, vals, cur, act) {
      return '<span class="app-segmented">' + vals.map(function (v) {
        return '<button type="button" class="' + (v === cur ? 'is-active' : '') + '" data-act="' + act + '" data-scope="' + scope + '" data-v="' + v + '">' + v + '</button>';
      }).join('') + '</span>';
    },
    clsSeg: function (scope) {
      var u = P.ui[scope];
      return P.h.seg(scope, ['全部', '1班', '2班'], u.cls, 'cls');
    },
    ghost: function (which) {
      return which === 1
        ? '<span class="ghost-chip">原“编排讲评”按钮 → 已移到“课堂讲评”标签' + P.h.nb(1) + '</span>'
        : '<span class="ghost-chip">原“考试”下拉 → 跟随左侧“当前考试”' + P.h.nb(2) + '</span>';
    },
  };
  P.tabs = P.tabs || {};

  P.tabs.overview = function () {
    var isC = P.state.variant === 'C';
    return '<div class="stat-grid">' + D.STATS.map(function (s) {
      return '<div class="stat"><div class="k">' + s[0] + '</div><div class="v num">' + s[1] + '</div><div class="s">' + s[2] + '</div></div>';
    }).join('') + '</div>'
      + '<div class="todo-bar"><span class="t">复核 · 已全部确认</span><span class="end">'
      + (isC ? '<a class="todo-link" href="javascript:void 0" data-act="nav" data-to="research">看这张卷出得怎么样 → 试卷评价' + P.h.nb(3) + '</a>' : '')
      + '<button class="btn primary" data-act="toast" data-msg="原型演示：看卷 10 分钟">看卷 10 分钟</button>'
      + '<button class="btn ghost" data-act="toast" data-msg="原型演示：抽查复核">抽查复核</button></span></div>'
      + '<div class="rcard"><div class="rcard-h"><h2>分数段</h2><span class="meta">按总分得分率 · 共 88 人</span></div><div class="rcard-b">'
      + D.BANDS.map(function (b) {
        return '<div class="band-row"><span class="lb">' + b[0] + ' <span class="rg">' + b[1] + '</span></span><span class="band-bar"><i style="width:' + Math.round(b[2] / 88 * 100) + '%"></i></span><span class="ct num">' + b[2] + ' 人</span></div>';
      }).join('') + '</div></div>'
      + '<div class="rcard"><div class="rcard-h"><h2>失分最多的题</h2><span class="meta">按得分率从低到高</span></div><div class="rcard-b">'
      + D.WORST.map(function (qq) {
        return '<div class="wq-row"><span class="qn">第 ' + qq.id + ' 题</span><span class="qt">' + qq.type + '</span><span class="band-bar"><i style="width:' + qq.rate + '%"></i></span><span class="rt num">' + qq.rate + '%</span><a class="rk" href="javascript:void 0" data-act="tab" data-tab="analysis">看诊断</a></div>';
      }).join('') + '</div></div>';
  };

  P.tabs.details = function () {
    var u = P.ui.details;
    return '<div class="toolbar"><span class="subnav-lab">班级</span>' + P.h.clsSeg('details')
      + '<span class="sp"></span><span class="chips"><i class="chip">成绩完整 88/88 人</i><i class="chip">平均 71.4 · 最高 98 · 最低 31</i></span></div>'
      + '<div class="rcard"><div class="rcard-h"><h2>成绩明细</h2><span class="meta">热力按该题得分率着色</span></div><div class="rcard-b mx-wrap"><table class="mx">'
      + '<thead><tr><th>学生</th>' + D.MIDS.map(function (id) { return '<th>题' + id + '</th>'; }).join('') + '<th>当前总分</th></tr></thead><tbody>'
      + D.MAT.filter(function (m) { return u.cls === '全部' || m.cls === u.cls; }).map(function (m) {
        return '<tr><td class="nm"><button class="rep-btn" data-act="toast" data-msg="原型演示：个人报告">' + m.rep + '</button>' + m.name + ' <span class="dim" style="font-size:12px">' + m.cls + '</span></td>'
          + m.scores.map(function (sc, i) {
            var full = D.q(D.MIDS[i]).full, p = sc / full;
            var cls = p >= .85 ? 'hi1' : p >= .6 ? 'hi2' : p > 0 ? 'hi3' : 'hi0';
            return '<td><span class="heat ' + cls + '">' + sc + '/' + full + '</span></td>';
          }).join('')
          + '<td class="num"><b>' + m.total + '</b></td></tr>';
      }).join('') + '</tbody></table><div class="legend">✓ 报告已生成　↻ 可更新　○ 未生成</div></div></div>';
  };

  P.tabs.analysis = function () {
    var u = P.ui.analysis, sel = u.q < D.DIAG.length ? u.q : 0;
    var qq = D.DIAG[sel], det = D.diagDetail(qq);
    return '<div class="toolbar"><span class="subnav-lab">班级</span>' + P.h.clsSeg('analysis')
      + '<span class="meta-t">满分 100 分 · 参考 88 人 · 批改完成 11-08</span><span class="note-i">含学生姓名，请勿直接外发</span>'
      + (P.state.notes ? P.h.ghost(1) : '') + '<span class="sp"></span></div>'
      + '<div class="diag"><div class="diag-l">' + D.DIAG.map(function (x, i) {
        return '<button class="diag-q' + (i === sel ? ' active' : '') + '" data-act="diagq" data-i="' + i + '"><span>第 ' + x.id + ' 题 · ' + x.type + '</span><small>' + x.rate + '%</small></button>';
      }).join('') + '</div><div class="diag-r"><h3>第 ' + qq.id + ' 题 · ' + qq.type + ' <span class="dim" style="font-size:13px;font-weight:400">得分率 ' + qq.rate + '%</span></h3>'
      + '<div class="kv"><div><b class="num">' + qq.rate + '%</b><span>得分率</span></div><div><b class="num">' + qq.disc + '</b><span>区分度</span></div><div><b class="num">' + qq.full + '</b><span>满分</span></div></div>'
      + '<div class="rcard" style="margin-bottom:12px"><div class="rcard-h"><h2 style="font-size:14px">步骤失分</h2><span class="meta">失分学生占比</span></div><div class="rcard-b" style="padding:8px 16px">'
      + det.steps.map(function (s) { return '<div class="sbar"><span>' + s.name + '</span><span class="tr"><i style="width:' + s.lose + '%"></i></span><span class="pc num">' + s.lose + '%</span></div>'; }).join('')
      + '</div></div><h4 style="font-size:13px;color:var(--dim);margin:0 0 4px">典型错法</h4>'
      + det.misses.map(function (m) { return '<div class="drow"><span>' + m.text + '</span><span class="n num">' + m.cnt + ' 人</span></div>'; }).join('')
      + '</div></div>';
  };

  P.tabs.causes = function () {
    var C = D.CAUSES;
    return '<div class="toolbar"><span class="subnav-lab">班级</span>' + P.h.clsSeg('causes') + '</div>'
      + '<div class="cause-cards">' + C.top.map(function (t) {
        return '<div class="cause-card"><span class="tag">' + t[0] + '</span><h3>' + t[1] + '</h3><p>' + t[2] + '</p><div class="n">涉及多道题</div></div>';
      }).join('') + '</div>'
      + '<div class="rcard">' + C.groups.map(function (g) {
        return '<div class="cause-sec"><h3>' + g[0] + '</h3>' + g[1].map(function (t) {
          return '<div class="theme-row"><span>' + t[0] + '</span><span class="cnt num">' + t[1] + '</span><span class="qs">' + t[2] + '</span></div>';
        }).join('') + '</div>';
      }).join('') + '</div>';
  };
})();
