/* 原型公共层：状态、路由、图标、悬浮切换栏、事件委托。无模块、无网络。 */
window.Proto = (function () {
  var VARIANTS = ['A', 'B', 'C'];
  var VARIANT_NAMES = { A: 'A · 采用方案', B: 'B · 对比（未采用）', C: 'C · 对比（未采用）' };
  var ANALYSIS_OPTS = [['idle', '未开始'], ['running', '进行中'], ['done', '已完成'], ['blocked', '入库资料未完成']];
  var IMPORT_OPTS = [['empty', '待上传'], ['pending', '有待处理'], ['ready', '可确认·重新导入'], ['done', '导入完成']];
  var STEPS = ['draft', 'source', 'analysis', 'import'];

  var state = {
    variant: 'A', step: 'import', analysis: 'done', imp: 'pending',
    memo: {} // 内存交互状态（选择、展开、填写），切换步骤保留
  };

  function memo(k, d) { if (!(k in state.memo)) state.memo[k] = d; return state.memo[k]; }

  function readParams() {
    var q = new URLSearchParams(location.search);
    if (VARIANTS.indexOf(q.get('variant')) >= 0) state.variant = q.get('variant');
    if (STEPS.indexOf(q.get('step')) >= 0) state.step = q.get('step');
    var a = q.get('analysis'); if (ANALYSIS_OPTS.some(function (o) { return o[0] === a; })) state.analysis = a;
    var i = q.get('import'); if (IMPORT_OPTS.some(function (o) { return o[0] === i; })) state.imp = i;
  }

  function setParam(key, val) {
    state[key === 'import' ? 'imp' : key] = val;
    var q = new URLSearchParams(location.search);
    q.set('variant', state.variant);
    q.set('step', state.step);
    q.set('analysis', state.analysis);
    q.set('import', state.imp);
    history.replaceState(null, '', location.pathname + '?' + q.toString());
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function icon(name, cls) {
    return '<svg class="icon' + (cls ? ' ' + cls : '') + '" aria-hidden="true"><use href="#' + name + '"></use></svg>';
  }

  function stIcn(kind, txt) {
    var inner = txt || (kind === 'ok' ? icon('check') : kind === 'warn' || kind === 'bad' ? icon('triangle-alert') : '');
    return '<span class="st-icn ' + kind + '">' + inner + '</span>';
  }

  function seg(name, options, current) {
    return '<span class="segmented" role="group">' + options.map(function (o) {
      var val = typeof o === 'string' ? o : o.v;
      var lab = typeof o === 'string' ? o : o.l;
      return '<button type="button" data-seg="' + name + '" data-val="' + esc(val) + '"' +
        (val === current ? ' class="on"' : '') + '>' + esc(lab) + '</button>';
    }).join('') + '</span>';
  }

  /* —— 演示状态切换栏 —— */
  function buildPill() {
    var el = document.createElement('div');
    el.className = 'preview-pill';
    el.innerHTML =
      '<button class="pp-nav" type="button" data-pp="prev" aria-label="上一版式">' + icon('chevron-left') + '</button>' +
      '<span class="pp-name">' + VARIANT_NAMES[state.variant] + '</span>' +
      '<button class="pp-nav" type="button" data-pp="next" aria-label="下一版式">' + icon('chevron-right') + '</button>' +
      '<span class="pp-sep"></span><span>演示状态</span>' +
      '<label>分析入库 <select data-pp-sel="analysis">' + ANALYSIS_OPTS.map(function (o) {
        return '<option value="' + o[0] + '"' + (state.analysis === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
      }).join('') + '</select></label>' +
      '<label>导入成绩 <select data-pp-sel="imp">' + IMPORT_OPTS.map(function (o) {
        return '<option value="' + o[0] + '"' + (state.imp === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
      }).join('') + '</select></label>';
    document.body.appendChild(el);
  }

  function cycleVariant(dir) {
    var i = VARIANTS.indexOf(state.variant);
    setParam('variant', VARIANTS[(i + dir + 3) % 3]);
    render();
  }

  function render() {
    var page = document.getElementById('page');
    page.innerHTML = '';
    ({ A: window.VariantA, B: window.VariantB, C: window.VariantC })[state.variant].render(page, Proto);
    var old = document.querySelector('.preview-pill'); if (old) old.remove();
    buildPill();
  }

  /* —— 派生状态 —— */
  function derive() {
    var m = state.memo;
    var unresolvedLeft = DATA.imp.unresolved.filter(function (r, i) { return !m['stu' + i]; }).length;
    var full19 = m.full19 != null && m.full19 !== '' ? Number(m.full19) : null;
    var q16ok = !!m.q16mode;
    // pending 下 Q19 满分未填则合计待确定；其余场景满分已齐备（90 + Q19 的 10）
    var fullTotal = state.imp === 'pending' ? 90 + (full19 != null ? full19 : 0) : 100;
    var blockers = [];
    if (state.imp === 'pending') {
      if (unresolvedLeft > 0) blockers.push({ kind: 'students', text: '还有 ' + unresolvedLeft + ' 行学生未对应' });
      if (full19 == null) blockers.push({ kind: 'full19', text: '第 19 题满分待填写' });
    }
    // 第 16 题小问对应是警告，不阻断导入
    var q16warn = state.imp === 'pending';
    var seenTotal = 100;
    return { unresolvedLeft: unresolvedLeft, full19: full19, q16ok: q16ok, q16warn: q16warn, fullTotal: fullTotal, seenTotal: seenTotal, blockers: blockers };
  }

  /* —— 全局事件委托 —— */
  document.addEventListener('click', function (e) {
    var t = e.target.closest('[data-action], [data-pp], [data-seg], [data-step]');
    if (!t) return;
    if (t.dataset.pp === 'prev') return cycleVariant(-1);
    if (t.dataset.pp === 'next') return cycleVariant(1);
    if (t.dataset.seg) { state.memo[t.dataset.seg] = t.dataset.val; return render(); }
    if (t.dataset.step && !t.dataset.action) { setParam('step', t.dataset.step); return render(); }
    var act = t.dataset.action;
    var m = state.memo;
    switch (act) {
      case 'start-analysis':
        setParam('analysis', 'running'); render();
        setTimeout(function () { if (state.analysis === 'running') { setParam('analysis', 'done'); render(); } }, 3000);
        break;
      case 'cancel-analysis': setParam('analysis', 'idle'); render(); break;
      case 'resume-save': setParam('analysis', 'done'); render(); break;
      case 'confirm-import': setParam('import', 'done'); render(); break;
      case 'reimport': setParam('import', 'ready'); render(); break;
      case 'back': setParam('step', STEPS[Math.max(0, STEPS.indexOf(state.step) - 1)]); render(); break;
      case 'next-step': setParam('step', t.dataset.to); render(); break;
      case 'toggle': m[t.dataset.key] = !m[t.dataset.key]; render(); break;
      case 'pick-student': m.pickOpen = m.pickOpen === t.dataset.row ? null : t.dataset.row; render(); break;
      case 'choose-candidate': m['stu' + t.dataset.row] = t.dataset.name; m.pickOpen = null; render(); break;
      case 'skip-row': m['stu' + t.dataset.row] = '已跳过'; m.pickOpen = null; render(); break;
      case 'unresolve': delete m['stu' + t.dataset.row]; render(); break;
      case 'q16mode': m.q16mode = t.dataset.val; render(); break;
      case 'select-q': m.selQ = Number(t.dataset.q); render(); break;
      case 'go-item': m.bItem = t.dataset.item; setParam('step', t.dataset.step || state.step); render(); break;
      case 'go-tab': m.cTab = t.dataset.tab; render(); break;
      case 'toggle-cell': { var q = Number(t.dataset.q); m.cCell = m.cCell === q ? null : q; render(); break; }
      case 'go-section': {
        var sec = document.getElementById(t.dataset.to);
        if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
        break;
      }
      case 'noop': break;
    }
  });

  document.addEventListener('change', function (e) {
    var t = e.target;
    if (t.dataset.ppSel) { setParam(t.dataset.ppSel === 'imp' ? 'import' : 'analysis', t.value); return render(); }
    if (t.dataset.role === 'overwrite') { state.memo.overwrite = t.checked; return render(); }
    if (t.dataset.role === 'full19') { state.memo.full19 = t.value; return render(); }
    if (t.dataset.role === 'memo-check') { state.memo[t.dataset.key] = t.checked; return render(); }
    if (t.dataset.role === 'memo-sel') { state.memo[t.dataset.key] = t.value; return; }
  });

  document.addEventListener('input', function (e) {
    var t = e.target;
    if (t.dataset.role === 'full19') { state.memo.full19 = t.value; render(); }
  });

  document.addEventListener('keydown', function (e) {
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'select' || tag === 'textarea') return;
    if (e.key === 'ArrowLeft') cycleVariant(-1);
    if (e.key === 'ArrowRight') cycleVariant(1);
  });

  readParams();
  return {
    state: state, memo: memo, setParam: setParam, render: render, derive: derive,
    esc: esc, icon: icon, stIcn: stIcn, seg: seg, STEPS: STEPS
  };
})();
