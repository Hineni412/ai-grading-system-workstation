const knowledgeTabs = [
  ['学情', true],
  ['出训练', false],
  ['训练卷', false],
]

const basketTabs = [
  ['自主选题', false],
  ['班级组卷', true],
  ['整理与出卷', false],
]

function trend(points, description) {
  return `<svg class="sample-trend" viewBox="0 0 126 23" role="img" aria-label="${description}">
    <polyline points="${points.map(([x, y]) => `${x},${y}`).join(' ')}" fill="none" stroke="currentColor" stroke-width="1.6"/>
    ${points.map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2.7" fill="currentColor"/>`).join('')}
  </svg>`
}

const knowledgeScreens = {
  overview({ style, notice }) {
    const besideScope = style === 'inline' || style === 'chip'
    return previewScreen('知识与训练', knowledgeTabs, `
      <div class="app-row scope-line">
        <strong>八年级上册</strong><span class="app-muted">本学期 6 场考试 + 已发布训练</span>
        ${besideScope ? notice() : ''}
        <div class="app-row scope-options">
          <span class="app-muted">班级</span>${segments(['全部', '9 班', '10 班'])}
        </div>
        <div class="app-push">${segments(['看学生', '看题型'])}</div>
      </div>
      ${besideScope ? '' : notice(style === 'card' ? 'notice-right' : '')}
      <div class="app-row query-line">
        <span class="app-muted">考试范围</span>${picker('本学期全部（6 场）')}
        ${picker('全部档次')}${picker('全部条件')}
        <span class="app-filter app-push app-muted">姓名或学号</span><span class="app-muted">显示 48 人</span>
      </div>
      <table class="sample-table standings" aria-label="示例学生学情">
        <thead><tr><th>学生</th><th>班</th><th>档次</th><th>位置</th><th>各场走势</th><th>最近</th><th>明显薄弱题型</th></tr></thead>
        <tbody>
          <tr class="standings-group"><th colspan="7" scope="rowgroup">培优</th></tr>
          <tr><th scope="row">学生甲 <small>T001</small></th><td>9 班</td><td><span class="tier-sample">培优</span></td><td>第 1</td><td>${trend([[6,8],[28,8],[51,9],[73,7],[95,7],[118,7]], '6 场考试位置走势大致持平')}</td><td>持平</td><td>0</td></tr>
          <tr><th scope="row">学生乙 <small>T002</small></th><td>10 班</td><td><span class="tier-sample">培优</span></td><td>第 2</td><td>${trend([[6,17],[28,14],[51,15],[73,11],[95,10],[118,8]], '6 场考试位置走势上升')}</td><td>上升</td><td>1</td></tr>
          <tr><th scope="row">学生丙 <small>T003</small></th><td>9 班</td><td><span class="tier-sample">培优</span></td><td>第 3</td><td>${trend([[6,9],[28,8],[51,9],[73,10],[95,10],[118,11]], '6 场考试位置走势大致持平')}</td><td>持平</td><td>0</td></tr>
        </tbody>
      </table>
    `, 'screen-overview')
  },

  matching({ style, phase, scene, notice }) {
    const isCurrent = style === 'current'
    const isWaiting = phase === 'waiting'
    const isReady = phase === 'done'
    const hasCount = !isWaiting && (isCurrent || isReady)
    return previewScreen('组卷', basketTabs, `
      <div class="app-row app-panel assembly-scope">
        <span class="app-muted">班级（可多选）</span>
        <span class="checked-sample">✓</span><strong>9 班</strong>
        <span class="app-muted">八年级上册 · 本学期考试与已发布训练</span>
        ${isCurrent && phase === 'start' ? demoAction(scene.action, 'advance', 'link app-push') : ''}
      </div>
      <div class="assembly-columns">
        ${previewPanel('要补的点', `<div class="panel-body targets">
          ${picker('全部章节')}
          <p class="app-muted">${isReady ? '已读取本学期依据' : '等待考试依据'}</p>
        </div>`)}
        ${previewPanel('配题', `<div class="panel-body candidates">
          <div class="app-row app-spread"><strong>候选题${hasCount ? ' 0' : ''}</strong>${picker('全部题型')}</div>
          ${isWaiting ? '<p class="loading-line" role="status"><span class="loading-mark" aria-hidden="true"></span>正在读取考试依据…</p>' : ''}
          ${phase === 'start' ? notice('', { action: !isCurrent }) : ''}
          ${isReady || (isCurrent && !isWaiting)
            ? '<p class="candidate-empty">当前条件下没有直接考查这个目标的合适题目。可调整题型、出卷设置或所选目标。</p>'
            : ''}
        </div>`)}
      </div>
    `, 'screen-assembly')
  },

  basket({ style, phase, notice }) {
    const inBasket = phase !== 'removed'
    const basketSummary = inBasket && style === 'chip' ? notice() : `<span class="app-tag">试卷篮 ${inBasket ? 1 : 0} 题</span>`
    return previewScreen('组卷', basketTabs, `
      <div class="assembly-columns assembly-action">
        ${previewPanel('要补的点', '<div class="panel-body targets"><div class="selected-target"><strong>分式的加减</strong><small>八年级上册</small></div></div>')}
        ${previewPanel('配题', `<div class="panel-body candidates">
          <div class="app-row app-spread"><strong>候选题 1</strong>${basketSummary}</div>
          ${style === 'current' && inBasket ? notice() : ''}
          <article class="question-sample">
            <div class="app-row">
              <strong>候选 1 · 填空题</strong><span class="app-tag">直接考查</span>
              ${inBasket
                ? `${style === 'inline' ? notice('app-push') : '<span class="app-push state-ok">已加入 ✓</span>'}${demoAction('移出', 'remove', 'link')}`
                : demoAction('加入', 'add', 'primary app-push')}
            </div>
            <p class="math-line">化简 <span class="fraction"><span>2</span><span>x</span></span> + <span class="fraction"><span>3</span><span>x</span></span> = <span class="answer-line"></span>。</p>
            <small class="app-muted">分式加减 · 同分母</small>
          </article>
        </div>`)}
      </div>
      ${inBasket && phase !== 'dismissed' && style === 'card' ? notice('notice-float', { close: true }) : ''}
    `, 'screen-assembly')
  },

  ledger({ style, phase, scene, notice }) {
    const isReady = phase === 'done'
    return previewScreen('训练回收', [], `
      <div class="ledger-layout">
        ${previewPanel('学生队列', `<div class="panel-body targets"><div class="selected-target">
          <strong>学生甲</strong><small>${isReady ? '已更新掌握度' : '有修改待确认'}</small>
        </div><div class="student-queue-row">学生乙 <small>已确认</small></div></div>`)}
        ${previewPanel('判定点台账', `<div class="panel-body work-detail">
          <div class="app-row app-spread">
            <div><strong>学生甲</strong><p class="app-muted">达成 3 / 4 点</p></div>
            ${isReady ? '<span class="app-tag is-ok">掌握度已更新</span>' : demoAction(scene.action, 'advance', 'primary')}
          </div>
          <div class="app-row ledger-tools">${segments(['逐点结果','掌握度变化'], 1)}
            ${!isReady && (style === 'inline' || style === 'chip') ? notice('', { action: false }) : ''}
          </div>
          ${!isReady && (style === 'current' || style === 'card') ? notice('', { action: false }) : ''}
          <table class="sample-table">
            <thead><tr><th>题目</th><th>判定点</th><th>达成点数</th></tr></thead>
            <tbody>
              <tr><th scope="row">第 1 题</th><td>通分、合并</td><td>2 / 2</td></tr>
              <tr><th scope="row">第 2 题</th><td>计算、化简</td><td>1 / 2</td></tr>
            </tbody>
          </table>
        </div>`)}
      </div>
    `)
  },

  restore({ style, phase, notice }) {
    const isReady = phase === 'done'
    return previewScreen('题库', [['按题目', true], ['按试卷', false], ['待处理', false]], `
      ${!isReady && style === 'current' ? notice() : ''}
      <div class="app-row query-line">
        ${picker('八年级上册')}${picker('全部章节')}${picker('全部题型')}
        <span class="app-filter app-push app-muted">搜索题目</span>
      </div>
      <section class="app-panel">
        <div class="panel-head app-row">
          <h3>题目列表 <span class="app-muted">${isReady ? 3 : 2} 题</span></h3>
          ${!isReady && (style === 'inline' || style === 'chip') ? notice() : ''}
        </div>
        ${!isReady && style === 'card' ? `<div class="panel-body card-inset">${notice()}</div>` : ''}
        <table class="sample-table">
          <thead><tr><th>题目</th><th>题型</th><th>章节</th></tr></thead>
          <tbody>
            <tr><th scope="row">因式分解：x² − 9</th><td>填空题</td><td>整式的乘除与因式分解</td></tr>
            <tr><th scope="row">计算：(x + 2)(x − 2)</th><td>解答题</td><td>整式的乘除与因式分解</td></tr>
            ${isReady ? '<tr class="restored-row"><th scope="row">化简：1/x + 2/x</th><td>填空题</td><td>分式</td></tr>' : ''}
          </tbody>
        </table>
      </section>
    `)
  },

  drawer({ style, phase, notice }) {
    const isEditing = phase === 'done'
    if (isEditing) {
      return previewScreen('组卷', [['班级组卷', false], ['整理与出卷', true]], previewPanel('示例试卷', `
        <div class="panel-body work-detail">
          <p>可用 1 题 · 待核对 1 题</p>
          <div class="file-line"><span>第 2 题</span><strong class="text-warning">题目已不可用</strong></div>
          ${demoAction('返回试卷篮', 'back', 'link')}
        </div>`))
    }
    return previewScreen('组卷', basketTabs, `
      <div class="drawer-scene">
        <div class="drawer-background" aria-hidden="true">
          ${previewPanel('要补的点', '<div class="panel-body targets"><div class="selected-target"><strong>分式的加减</strong></div></div>')}
          ${previewPanel('配题', '<div class="panel-body"><p>分式的加减 · 候选题 2</p></div>')}
        </div>
        <div class="drawer-mask" aria-hidden="true"></div>
        <section class="basket-drawer" aria-label="试卷篮">
          <div class="panel-head"><h3>试卷篮</h3><span class="app-muted">示例试卷</span></div>
          <div class="panel-body work-detail">
            <p><strong>2 题</strong> <span class="app-muted">· 可用 1 题</span></p>
            ${style === 'current' || style === 'card' ? notice() : ''}
            <div class="file-line"><strong>第 1 题</strong><span>分式加减</span></div>
            <div class="file-line missing-file">
              <strong>第 2 题</strong>
              ${style === 'inline' || style === 'chip' ? notice() : '<span class="text-warning">题目已不可用</span>'}
            </div>
          </div>
          <footer class="panel-foot">${demoAction('去整理与出卷 →', 'advance', 'primary')}</footer>
        </section>
      </div>
    `, 'screen-drawer')
  },
}
