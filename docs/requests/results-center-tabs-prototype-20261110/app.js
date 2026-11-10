// app.js — shell, state, URL sync (?variant&tab&notes), prototype controls.
(function () {
  var P = window.PROTO, D = P.data;
  P.state = { variant: 'A', tab: 'overview', notes: 1, page: 'results' };
  P.ui = {
    details: { cls: '全部' }, analysis: { cls: '全部', q: 0 }, causes: { cls: '全部' },
    lesson: { cls: '全部', order: '章', sel: 0, rev: {} }, paper: { cls: '全部' }, pc: false,
  };
  P.groupLast = { scores: 'overview', analysis: 'analysis', lesson: 'lesson' };
  var app = document.getElementById('app'), toastEl = document.getElementById('toast'), toastTimer = null;
  var ORDER = ['A', 'B', 'C'];

  function ic(id) { return '<svg class="icon"><use href="#' + id + '"></use></svg>'; }

  function validTabs(v) {
    var t = P.variants[v].tabs.slice();
    if (P.variants[v].research) t.push('research');
    return t;
  }
  function readURL() {
    var q = new URLSearchParams(location.search);
    var v = q.get('variant');
    if (v && P.variants[v]) P.state.variant = v;
    P.state.notes = q.get('notes') === '0' ? 0 : 1;
    var t = q.get('tab');
    if (t === 'research' && P.variants[P.state.variant].research) { P.state.page = 'research'; P.state.tab = 'overview'; }
    else if (t && validTabs(P.state.variant).indexOf(t) >= 0) { P.state.page = 'results'; P.state.tab = t; }
    else { P.state.page = 'results'; P.state.tab = P.variants[P.state.variant].tabs[0]; }
  }
  function writeURL() {
    history.replaceState(null, '', '?variant=' + P.state.variant + '&tab=' + (P.state.page === 'research' ? 'research' : P.state.tab) + '&notes=' + (P.state.notes ? 1 : 0));
  }
  function toast(msg) {
    toastEl.textContent = msg; toastEl.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { toastEl.hidden = true; }, 1800);
  }
  function setTab(t) {
    if (P.variants[P.state.variant].tabs.indexOf(t) < 0) return;
    P.state.tab = t; P.state.page = 'results';
    P.groupLast[P.groupOf(t)] = t;
    writeURL(); render();
  }
  function cycle(d) {
    var i = ORDER.indexOf(P.state.variant);
    P.state.variant = ORDER[(i + d + 3) % 3];
    var v = P.variants[P.state.variant];
    if (P.state.page === 'research' && !v.research) P.state.page = 'results';
    if (!v.research && P.state.tab === 'paper') P.state.tab = 'overview';
    if (v.tabs.indexOf(P.state.tab) < 0) P.state.tab = v.tabs[0];
    writeURL(); render();
  }

  function navBtn(to, label, icon, active, badge) {
    return '<button class="nav-link' + (active ? ' active' : '') + '" data-act="nav" data-to="' + to + '">' + ic(icon) + '<span>' + label + '</span>' + (badge || '') + '</button>';
  }
  function sidebar(v, active) {
    var teach;
    if (v.research) teach = navBtn('research', '教研提升', 'graduation-cap', active === 'research', P.h.nb(2));
    else teach = P.state.notes ? '<div class="nav-ghost">教研提升（并入成绩中心）' + P.h.nb(3) + '</div>' : '';
    return '<aside class="sidebar">'
      + '<a class="brand" href="index.html"><img src="brand-mark.svg" alt=""><span><strong>阅知</strong><small>阅卷与教学</small></span></a>'
      + '<button class="exam-card" data-act="toast" data-msg="原型演示：考试切换"><span class="lb">当前考试</span><span class="nm">' + D.EXAM + '</span><span class="mt">八年级上册 · 已出分</span></button>'
      + '<button class="quick-jump" data-act="toast" data-msg="原型演示：快速跳转">' + ic('search') + '<span>快速跳转</span></button>'
      + '<nav class="nav">'
      + '<div class="nav-group"><p>考试与阅卷</p>'
      + navBtn('other:考试配置', '考试配置', 'file-text')
      + navBtn('other:考试批改', '考试批改', 'circle-check')
      + navBtn('results', '成绩中心', 'chart-column-increasing', active === 'results')
      + '</div><div class="nav-group"><p>题库与组卷</p>'
      + navBtn('other:题库管理', '题库管理', 'book-open')
      + navBtn('other:组卷工作台', '组卷工作台', 'layers')
      + '</div><div class="nav-group"><p>教学分析</p>'
      + navBtn('other:知识与训练', '知识与训练', 'network') + teach
      + '</div></nav>'
      + '<div class="side-foot"><div class="nav-group">' + navBtn('other:设置', '设置', 'settings') + '</div></div>'
      + '</aside>';
  }
  function badgeFor(t) {
    if (!P.state.notes) return '';
    if (t === 'lesson') return P.h.nb(1);
    if (t === 'paper') return P.h.nb(2);
    return '';
  }
  function tabsNav(v) {
    if (v.key === 'B') {
      var g = P.groupOf(P.state.tab);
      return ['scores', 'analysis', 'lesson'].map(function (k) {
        var m = P.l1[k];
        return '<button class="page-tab' + (k === g ? ' active' : '') + '" data-act="l1" data-g="' + k + '">' + ic(m.icon) + '<span>' + m.label + '</span>' + badgeFor(k === 'lesson' ? 'lesson' : '') + '</button>';
      }).join('');
    }
    return v.tabs.map(function (t) {
      var m = P.tabMeta[t];
      return '<button class="page-tab' + (t === P.state.tab ? ' active' : '') + '" data-act="tab" data-tab="' + t + '">' + ic(m.icon) + '<span>' + m.label + '</span>' + badgeFor(t) + '</button>';
    }).join('');
  }
  function subnav() {
    var v = P.variants[P.state.variant];
    if (P.state.page === 'research' || v.key !== 'B') return '';
    var g = P.groupOf(P.state.tab);
    if (g === 'lesson' || v.groups[g].length < 2) return '';
    return '<div class="subnav"><span class="app-segmented">' + v.groups[g].map(function (t) {
      var m = P.tabMeta[t];
      return '<button type="button" class="' + (t === P.state.tab ? 'is-active' : '') + '" data-act="tab" data-tab="' + t + '">' + ic(m.icon) + m.label + badgeFor(t) + '</button>';
    }).join('') + '</span>' + P.h.nb(4) + '</div>';
  }
  function header(v) {
    var isRes = P.state.page === 'research';
    var tabs = isRes
      ? '<button class="page-tab active">' + ic('clipboard-check') + '<span>试卷评价</span></button>'
      : tabsNav(v);
    return '<header class="page-header"><div class="ph-lead"><h1>' + (isRes ? '教研提升' : '成绩中心') + '</h1><span class="ph-meta">' + D.META + '</span></div>'
      + '<nav class="page-tabs" aria-label="成绩中心页面">' + tabs + '</nav>'
      + '<div class="header-actions">'
      + ((isRes || P.state.tab !== 'lesson') ? '<button class="btn" data-act="toast" data-msg="原型演示：AI 整理">' + ic('sparkles') + 'AI 整理</button>' : '')
      + '<button class="btn" data-act="toast" data-msg="原型演示：导出">' + ic('download') + '导出</button>'
      + '</div></header>';
  }
  function notesPanel() {
    if (!P.state.notes) return '';
    var v = P.state.variant;
    if (P.ui.pc) return '<button class="notes-collapsed" data-act="pcollapse" aria-label="展开改动说明">本方案改了什么</button>';
    return '<aside class="notes-panel" aria-label="本方案改了什么"><h3>本方案改了什么'
      + '<button class="icon-btn" data-act="pcollapse" aria-label="折叠">' + ic('chevron-right') + '</button></h3>'
      + '<div class="notes-body"><ol>' + P.notes[v].map(function (n) { return '<li>' + n + '</li>'; }).join('') + '</ol>'
      + '<div class="tbl-cap">入口对照</div><table class="ntable"><thead><tr><th>要做的事</th><th>现在</th><th>本方案</th></tr></thead><tbody>'
      + P.matrix.map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2][v] + '</td></tr>'; }).join('')
      + '</tbody></table></div></aside>';
  }
  function pill() {
    var v = P.variants[P.state.variant];
    return '<div class="proto-pill"><div class="pill-row">'
      + '<button data-act="vprev" aria-label="上一个方案">◀</button>'
      + '<button class="pill-var" data-act="vnext">' + v.key + ' ' + v.name + '</button>'
      + '<button data-act="vnext" aria-label="下一个方案">▶</button>'
      + '<span class="pill-sep"></span>'
      + '<button data-act="notes" class="' + (P.state.notes ? 'pill-on' : 'pill-off') + '">改动标注：' + (P.state.notes ? '开' : '关') + '</button>'
      + '</div><div class="pill-strip">原型 · 合成数据 · 不读真实数据 · 不调用模型</div></div>';
  }
  function render() {
    var v = P.variants[P.state.variant];
    app.innerHTML = '<div class="app-shell">'
      + sidebar(v, P.state.page === 'research' ? 'research' : 'results')
      + '<div class="page">' + header(v) + subnav()
      + '<main id="main" tabindex="-1">' + (P.state.page === 'research' ? P.tabs.paper(true) : P.tabs[P.state.tab]()) + '</main></div>'
      + '</div>' + notesPanel() + pill();
    var np = app.querySelector('.notes-panel, .notes-collapsed');
    if (np) {
      var hb = app.querySelector('.page-header').getBoundingClientRect().bottom;
      var pt = app.querySelector('.proto-pill').getBoundingClientRect().top;
      np.style.top = (hb + 8) + 'px';
      np.style.maxHeight = Math.max(140, pt - hb - 16) + 'px';
    }
  }

  document.addEventListener('click', function (e) {
    var el = e.target.closest ? e.target.closest('[data-act]') : null;
    if (!el) return;
    var act = el.dataset.act, v = P.variants[P.state.variant];
    if (act === 'nav') {
      var to = el.dataset.to;
      if (to === 'results') { P.state.page = 'results'; writeURL(); render(); }
      else if (to === 'research' && v.research) { P.state.page = 'research'; writeURL(); render(); }
      else toast('原型只演示成绩中心');
    } else if (act === 'tab') setTab(el.dataset.tab);
    else if (act === 'l1') { var g = el.dataset.g; setTab(P.groupLast[g] || v.groups[g][0]); }
    else if (act === 'cls') { P.ui[el.dataset.scope].cls = el.dataset.v; render(); }
    else if (act === 'seg') { P.ui.lesson.order = el.dataset.v; render(); }
    else if (act === 'diagq') { P.ui.analysis.q = +el.dataset.i; render(); }
    else if (act === 'lesel') { P.ui.lesson.sel = +el.dataset.i; P.ui.lesson.rev = {}; render(); }
    else if (act === 'reveal') { P.ui.lesson.rev[el.dataset.i] = 1; render(); }
    else if (act === 'toast') toast(el.dataset.msg || '原型演示');
    else if (act === 'vprev') cycle(-1);
    else if (act === 'vnext') cycle(1);
    else if (act === 'notes') { P.state.notes = P.state.notes ? 0 : 1; writeURL(); render(); }
    else if (act === 'pcollapse') { P.ui.pc = !P.ui.pc; render(); }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    cycle(e.key === 'ArrowRight' ? 1 : -1);
  });

  readURL(); render();
})();
