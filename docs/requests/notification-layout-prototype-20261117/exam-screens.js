const examScreens = {
  upload({ style, phase, notice }) {
    const isReady = phase === 'done'
    return previewScreen('考试配置', [['考试信息', false], ['上传与拆题', true], ['分析并入库', false]], `
      ${previewPanel('上传试题与答案', `<div class="panel-body work-detail">
        <p class="app-muted">示例考试 · 八年级上册</p>
        <div class="source-file">
          <span class="app-muted">所选文件</span>
          <div class="app-row file-controls">
            <strong class="${isReady ? '' : 'text-error'}">八年级练习.${isReady ? 'pdf' : 'doc'}</strong>
            ${isReady ? '<span class="app-tag is-ok">可上传</span>' : demoAction('重新选择', 'advance')}
            <span class="app-push mock-action ${isReady ? '' : 'mock-disabled'}">上传并拆题</span>
          </div>
          ${!isReady && (style === 'inline' || style === 'chip') ? notice() : ''}
        </div>
        ${!isReady && (style === 'current' || style === 'card') ? notice() : ''}
      </div>`)}
      ${previewPanel('拆题结果', '<p class="candidate-empty">上传试卷后，可在这里核对题目。</p>')}
    `)
  },

  preflight({ style, phase, notice }) {
    const isReady = phase === 'done'
    const loading = phase === 'waiting'
    return previewScreen('扫描批改', [['预检与调整', true], ['方案与批改', false]], `
      ${previewPanel('预检与调整', `<div class="panel-body work-detail">
        <div class="app-row"><strong>八年级练习 · 9 班</strong><span class="app-muted">本机识别</span>
          ${isReady ? '<span class="app-tag is-ok">预检已更新</span>' : ''}
          ${phase === 'start' && (style === 'inline' || style === 'chip') ? notice() : ''}
        </div>
        ${phase === 'start' && (style === 'current' || style === 'card') ? notice() : ''}
        ${loading ? '<p class="loading-line" role="status"><span class="loading-mark" aria-hidden="true"></span>正在预检示例答卷…</p>' : ''}
        <div class="app-row preflight-counts">
          <span>扫描 <strong>${isReady ? 28 : 26}</strong> 份</span>
          <span>已匹配 <strong>${isReady ? 28 : 26}</strong> 份</span>
          <span>对应 <strong>${isReady ? 28 : 26}</strong> 名学生</span>
          <span>有效可批改 <strong>${isReady ? 28 : 26}</strong> 份</span>
        </div>
        <table class="sample-table">
          <thead><tr><th>答卷</th><th>对应学生</th><th>核对状态</th></tr></thead>
          <tbody><tr><th scope="row">答卷 01</th><td>学生甲</td><td>已匹配</td></tr>
          <tr><th scope="row">答卷 02</th><td>学生乙</td><td>已匹配</td></tr></tbody>
        </table>
      </div>`)}
    `)
  },

  save({ style, phase, notice }) {
    const isReady = phase === 'done'
    const loading = phase === 'waiting'
    return previewScreen('模板划区', [['样卷正面', true], ['样卷反面', false]], `
      <div class="app-row app-panel editor-toolbar">
        <strong>题框草稿</strong>
        <span class="app-muted">已框 2 题</span>
        ${isReady ? '<span class="app-tag is-ok app-push">草稿已保存</span>' : ''}
        ${loading ? '<span class="loading-line app-push" role="status"><span class="loading-mark" aria-hidden="true"></span>正在保存草稿…</span>' : ''}
        ${phase === 'start' && (style === 'inline' || style === 'chip') ? notice('notice-save') : ''}
      </div>
      ${phase === 'start' && (style === 'current' || style === 'card') ? notice(style === 'card' ? 'notice-right' : '') : ''}
      <div class="sheet-canvas">
        <div class="sample-paper">
          <div class="paper-caption">八年级数学练习</div>
          <div class="sample-box name-box">姓名区</div>
          <div class="sample-box">第 1 题</div>
          <div class="sample-box">第 2 题</div>
        </div>
      </div>
    `, 'screen-save')
  },

  sample({ style, notice }) {
    return previewScreen('成绩中心', [['成绩总览', false], ['试题诊断', false], ['试卷评价', true]], `
      ${style === 'current' ? notice() : ''}
      ${previewPanel('八年级练习', `<div class="panel-body work-detail">
        <div class="app-row app-spread">
          ${picker('9 班')}
          <div class="app-row sample-count"><span>参考 <strong>8</strong> 人</span>
            ${style === 'inline' || style === 'chip' ? notice() : ''}</div>
        </div>
        ${style === 'card' ? notice('notice-right') : ''}
        <div class="metric-row">
          <div><span>卷面满分</span><strong>100 <small>分</small></strong></div>
          <div><span>平均分</span><strong>74.5 <small>分</small></strong></div>
          <div><span>平均得分率</span><strong>74.5<small>%</small></strong></div>
        </div>
      </div>`)}
      ${previewPanel('可能要改的题', `<div class="panel-body"><div class="file-line">
        <strong>第 6 题</strong><span>选择题</span><span class="app-push app-muted">区分度 0.18</span>
      </div></div>`)}
    `)
  },

  import({ style, phase, notice }) {
    if (phase === 'scores' || phase === 'mastery') {
      const title = phase === 'scores' ? '成绩中心' : '学情'
      return previewScreen(title, [], previewPanel('八年级练习', `<div class="panel-body work-detail">
        <p>9 班 · 已导入 28 名学生</p>
        ${demoAction('返回导入结果', 'back', 'link')}
      </div>`))
    }
    const inTitle = style === 'inline' || style === 'chip'
    return previewScreen('导入成绩', [['考试配置', false], ['导入成绩', true]], `
      <section class="app-panel">
        <header class="panel-head app-row"><h3>导入结果</h3>${inTitle ? notice() : ''}</header>
        <div class="panel-body work-detail">
          ${inTitle ? '' : notice()}
          <div class="app-row">
            ${demoAction('去成绩中心查看 →', 'scores', 'link')}
            ${demoAction('去学情总览 →', 'mastery', 'link')}
          </div>
        </div>
      </section>
      ${previewPanel('本次导入', `<div class="panel-body">
        <div class="file-line"><strong>八年级练习</strong><span class="app-muted">9 班</span></div>
        <div class="file-line"><strong>成绩表</strong><span class="app-muted">示例成绩.xlsx</span></div>
      </div>`)}
    `)
  },

  backup({ style, phase, notice }) {
    const isReady = phase === 'done'
    return previewScreen('设置', [['数据与备份', true], ['学生名册', false], ['AI 服务', false]], `
      ${previewPanel('备份与恢复', `<div class="panel-body work-detail">
        <div class="app-row">
          <span class="mock-action ${isReady ? '' : 'mock-disabled'}">立即备份</span>
          <span class="mock-action ${isReady ? '' : 'mock-disabled'}">从备份恢复…</span>
          ${phase === 'start' && style === 'inline' ? notice() : ''}
        </div>
        ${phase === 'start' && style !== 'inline' ? notice('', { actionBelow: style === 'current' }) : ''}
        ${phase === 'waiting' ? '<p class="loading-line" role="status"><span class="loading-mark" aria-hidden="true"></span>正在刷新备份状态…</p>' : ''}
        ${isReady ? '<p class="state-ok" role="status">✓ 已确认，备份完成</p>' : ''}
        <p class="app-muted">手动与自动备份默认共留最新 1 份</p>
      </div>`)}
      ${previewPanel('备份记录', `<div class="panel-body">
        <div class="file-line"><strong>${isReady ? '示例备份 B' : '示例备份 A'}</strong>
          <span class="app-muted">${isReady ? '刚刚确认完成' : '上一次完成的备份'}</span></div>
      </div>`)}
    `)
  },
}
