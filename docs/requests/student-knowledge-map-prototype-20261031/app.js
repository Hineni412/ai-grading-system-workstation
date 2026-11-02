(function () {
  const params = new URLSearchParams(location.search);
  const validStudent = KG.students.some(s => s.id === params.get('student')) ? params.get('student') : 'lin';
  const validNode = KG.baseNodes.find(n => n.id === params.get('node'));
  const state = {
    variant: ['A', 'B', 'C'].includes(params.get('variant')) ? params.get('variant') : 'A',
    student: validStudent,
    chapter: validNode?.chapter || (KG.chapter(params.get('chapter')) ? params.get('chapter') : 'c2'),
    node: validNode?.id || 'r2', tab: 'graph', open: params.get('view') !== 'list',
    concern: false, evidenceNode: '', overlay: '', candidates: false, atlasDetail: false, nodes: KG.nodesFor(validStudent)
  };
  let returnFocus = null, toastTimer;
  const body = document.getElementById('personalBody');
  const overlay = document.getElementById('overlayRoot');
  function syncUrl() {
    const url = new URL(location.href);
    url.searchParams.set('variant', state.variant);
    url.searchParams.set('student', state.student);
    url.searchParams.set('chapter', state.chapter);
    if (state.node) url.searchParams.set('node', state.node); else url.searchParams.delete('node');
    if (!state.open) url.searchParams.set('view', 'list'); else url.searchParams.delete('view');
    history.replaceState(null, '', url);
  }
  function chooseChapter(id) {
    state.chapter = id;
    const rows = state.nodes.filter(n => n.chapter === id);
    state.node = (rows.find(n => n.tier === 'weak') || rows[0])?.id || '';
  }
  function renderRoster() {
    const query = document.getElementById('studentSearch').value.trim();
    const rows = KG.students.filter(s => `${s.name}${s.code}${s.className}`.includes(query));
    document.getElementById('rosterBody').innerHTML = rows.map(s => {
      const counts = KG.counts(KG.nodesFor(s.id));
      return `<tr><td><button class="student-name" data-action="student" data-student="${s.id}">${s.name}</button><br><span class="muted small">${s.code}</span></td><td>${s.className}</td><td>${s.recent}</td><td><span class="${counts.weak ? 'tier-weak' : 'muted'}">${counts.weak} 项</span></td><td>${counts.unsteady} 项</td><td><button class="text-button" data-action="student" data-student="${s.id}">查看个人详情 ${KG.icon('chevron-right', 15)}</button></td></tr>`;
    }).join('') || '<tr><td colspan="6" class="muted">没有匹配的示例学生，请更换姓名或学号。</td></tr>';
  }
  function renderMain(keepScroll = false) {
    const oldScroll = body.querySelector('.inspector-scroll')?.scrollTop || 0;
    const student = KG.students.find(s => s.id === state.student), counts = KG.counts(state.nodes);
    document.getElementById('personal').hidden = !state.open;
    document.body.dataset.personalOpen = String(state.open);
    document.getElementById('rosterPage').inert = state.open;
    document.getElementById('personalTitle').textContent = student.name;
    document.getElementById('studentAvatar').textContent = student.name[0];
    document.getElementById('studentMeta').textContent = `${student.className} · ${student.code}`;
    document.getElementById('studentSummary').innerHTML = counts.none === state.nodes.length ? '本学期尚无作答证据，不将无证据判为薄弱' : `<span class="tier-weak">明显薄弱 ${counts.weak} 项</span> · 还不稳 ${counts.unsteady} 项 · 已观测 ${state.nodes.length - counts.none} 个示例题型`;
    document.getElementById('studentPicker').value = state.student;
    document.getElementById('graphTab').setAttribute('aria-selected', String(state.tab === 'graph'));
    document.getElementById('evidenceTab').setAttribute('aria-selected', String(state.tab === 'evidence'));
    body.innerHTML = state.tab === 'evidence' ? KG.allEvidence(state) : ({ A: KG.renderA, B: KG.renderB, C: KG.renderC }[state.variant])(state);
    if (keepScroll && body.querySelector('.inspector-scroll')) body.querySelector('.inspector-scroll').scrollTop = oldScroll;
    document.body.dataset.variant = state.variant;
    document.querySelectorAll('[data-action="variant"]').forEach(el => {
      el.classList.toggle('active', el.dataset.variant === state.variant);
      el.setAttribute('aria-pressed', String(el.dataset.variant === state.variant));
    });
    syncUrl();
  }
  function renderOverlay(focus = true) {
    const oldScroll = overlay.querySelector('.sheet-content')?.scrollTop || 0;
    overlay.innerHTML = state.overlay === 'train' ? KG.trainingSheet(state) : state.overlay ? KG.evidenceSheet(state, state.overlay) : '';
    if (focus) overlay.querySelector('.sheet .icon-button')?.focus();
    else {
      const content = overlay.querySelector('.sheet-content');
      if (content) content.scrollTop = oldScroll;
      overlay.querySelector('[data-action="candidates"]')?.focus({ preventScroll: true });
    }
  }
  function closeOverlay() {
    state.overlay = '';
    overlay.innerHTML = '';
    if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    else body.querySelector(`[data-node="${state.node}"]`)?.focus({ preventScroll: true });
  }
  function setVariant(variant) {
    state.variant = variant;
    state.atlasDetail = false;
    renderMain(true);
  }
  function closePersonal() {
    state.open = false;
    renderMain();
    document.querySelector(`.student-name[data-student="${state.student}"]`)?.focus();
  }
  document.addEventListener('click', event => {
    const target = event.target.closest('[data-action]');
    if (!target || target.disabled) return;
    switch (target.dataset.action) {
      case 'close-personal': closePersonal(); break;
      case 'student':
        state.student = target.dataset.student;
        state.nodes = KG.nodesFor(state.student);
        state.open = true; state.tab = 'graph'; state.evidenceNode = '';
        if (!state.nodes.some(n => n.id === state.node)) chooseChapter(state.chapter);
        renderMain(); document.getElementById('graphTab').focus(); break;
      case 'chapter':
        chooseChapter(target.dataset.chapter); renderMain(); break;
      case 'node': {
        const node = state.nodes.find(n => n.id === target.dataset.node);
        if (state.variant === 'B') state.atlasDetail = true;
        state.node = node.id; state.chapter = node.chapter; renderMain();
        body.querySelector(`[data-node="${node.id}"]`)?.focus({ preventScroll: true });
        if (innerWidth <= 900 && state.variant === 'A') body.querySelector('.inspector')?.scrollIntoView({ block: 'start' });
        break;
      }
      case 'variant': setVariant(target.dataset.variant); break;
      case 'cycle': {
        const variants = ['A', 'B', 'C'];
        setVariant(variants[(variants.indexOf(state.variant) + Number(target.dataset.step) + 3) % 3]); break;
      }
      case 'tab':
        state.tab = target.dataset.tab; state.evidenceNode = ''; renderMain();
        document.getElementById(state.tab === 'graph' ? 'graphTab' : 'evidenceTab').focus(); break;
      case 'node-evidence':
        state.evidenceNode = state.node; state.tab = 'evidence'; renderMain();
        document.getElementById('evidenceTab').focus(); break;
      case 'all-evidence': state.evidenceNode = ''; renderMain(); break;
      case 'close-atlas': state.atlasDetail = false; renderMain(); break;
      case 'map-top': body.scrollTo({ top: 0 }); break;
      case 'evidence':
        returnFocus = target; state.overlay = target.dataset.ref; renderOverlay(); break;
      case 'train':
        returnFocus = target; state.overlay = 'train'; state.candidates = false; renderOverlay(); break;
      case 'candidates': state.candidates = !state.candidates; renderOverlay(false); break;
      case 'close-overlay': closeOverlay(); break;
    }
  });
  document.addEventListener('change', event => {
    if (event.target.id === 'studentPicker') {
      state.student = event.target.value; state.nodes = KG.nodesFor(state.student);
      renderRoster(); renderMain();
    }
    if (event.target.id === 'concernFilter') {
      state.concern = event.target.checked; renderMain(true);
      document.getElementById('concernFilter')?.focus();
    }
  });
  document.getElementById('studentSearch').addEventListener('input', renderRoster);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (state.overlay) { event.preventDefault(); closeOverlay(); }
      else if (state.open) { event.preventDefault(); closePersonal(); }
      return;
    }
    if (state.overlay) {
      if (event.key === 'Tab') {
        const focusable = [...overlay.querySelectorAll('button:not(:disabled),a[href],input,select,[tabindex="0"]')];
        const first = focusable[0], last = focusable.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
      return;
    }
    const element = event.target;
    if (element.closest('input,textarea,select,[contenteditable=true]')) return;
    if (element.matches('[role=button]') && ['Enter', ' '].includes(event.key)) {
      event.preventDefault(); element.dispatchEvent(new MouseEvent('click', { bubbles: true })); return;
    }
    if (['ArrowLeft', 'ArrowRight'].includes(event.key)) {
      event.preventDefault();
      const keys = ['A', 'B', 'C'];
      setVariant(keys[(keys.indexOf(state.variant) + (event.key === 'ArrowRight' ? 1 : 2)) % 3]);
    }
  });
  document.getElementById('studentPicker').innerHTML = KG.students.map(s => `<option value="${s.id}">${s.name} · ${s.className}</option>`).join('');
  KG.icons(document);
  renderRoster();
  if (!state.nodes.some(n => n.id === state.node && n.chapter === state.chapter)) chooseChapter(state.chapter);
  renderMain();
})();
