function previewScreen(title, tabs, body, className = '') {
  return `<div class="app-screen ${className}" aria-label="${title}界面示意">
    <header class="app-header">
      <h3>${title}</h3>
      <div class="app-tabs">${tabs.map(([label, active]) => `<span${active ? ' aria-current="page"' : ''}>${label}</span>`).join('')}</div>
    </header>
    <div class="app-content">${body}</div>
  </div>`
}

function previewPanel(title, body) {
  return `<section class="app-panel"><div class="panel-head"><h3>${title}</h3></div>${body}</section>`
}

function segments(labels, active = 0) {
  return `<div class="app-segments">${labels.map((label, index) =>
    `<span${index === active ? ' class="selected"' : ''}>${label}</span>`).join('')}</div>`
}

function picker(label) {
  return `<span class="app-picker">${label}<i class="chevron" aria-hidden="true"></i></span>`
}

function demoAction(label, action, style = '') {
  return `<button type="button" class="app-button ${style}" data-demo="${action}">${label}</button>`
}

function renderNotice(scene, style, extraClass, options = {}) {
  const current = style === 'current'
  const tone = (current && scene.currentTone) || scene.tone
  const role = ['warning', 'error'].includes(tone) && scene.id !== 'restore' ? 'alert' : 'status'
  const action = scene.action && options.action !== false ? demoAction(scene.action, 'advance', 'link') : ''
  const essential = scene.essential ? `<span class="notice-extra">${scene.essential}</span>` : ''
  const fullCopy = scene.headline
    ? `<strong>${scene.message}</strong>${scene.detail ? `<span class="notice-extra">${scene.detail}</span>` : ''}`
    : `<span>${scene.message}</span>`
  const mark = '<i class="notice-mark" aria-hidden="true"></i>'
  const dismiss = options.close
    ? '<button type="button" class="notice-close" data-demo="dismiss" aria-label="关闭轻提示">×</button>'
    : ''
  const className = `notice notice-${style} ${extraClass}`

  if (current || style === 'card') {
    return `<div class="${className}" data-tone="${tone}">
      ${mark}<div class="notice-copy" role="${role}">${fullCopy}${options.actionBelow ? action : ''}</div>
      ${options.actionBelow ? '' : action}${dismiss}</div>`
  }

  if (style === 'inline') {
    return `<div class="${className}" data-tone="${tone}">
      ${mark}<div class="notice-copy" role="${role}"><span>${scene.brief}</span>${essential}</div>${action}</div>`
  }

  const supportingText = scene.detail || scene.message
  return `<div class="${className}" data-tone="${tone}">
    <details class="notice-disclosure">
      <summary class="notice-pill">${mark}<span>${scene.short}</span><i class="chevron" aria-hidden="true"></i></summary>
      <div class="notice-popover">${supportingText}</div>
    </details>
    ${essential ? `<div class="notice-copy" role="${role}">${essential}</div>` : ''}${action}
  </div>`
}

;(() => {
  const root = document.getElementById('notice-layout')
  const carousel = root.querySelector('[data-variants]')
  const sceneNav = root.querySelector('[data-scenes]')
  const sceneMenu = root.querySelector('[data-scene-menu]')
  const dock = root.querySelector('[data-offline-styles]')
  const reset = root.querySelector('[data-reset]')
  const announcement = root.querySelector('[data-announcement]')
  const screens = { ...knowledgeScreens, ...examScreens }

  const parameters = new URLSearchParams(window.location.search)
  const hash = new URLSearchParams(window.location.hash.slice(1))
  let scene = noticeScenes.find(({ id }) => dock && id === (hash.get('scene') || parameters.get('scene'))) || noticeScenes[0]
  let styleIndex = dock ? Math.max(0, noticeStyles.findIndex(({ id }) => id === (hash.get('variant') || parameters.get('variant')))) : 0
  let phase = 'start'
  let transition

  const groups = [...new Set(noticeScenes.map(({ group }) => group))]
  sceneNav.innerHTML = groups.map(group => `<div class="scene-group"><h3>${group}</h3>
    ${noticeScenes.filter(item => item.group === group).map(item => `<button class="scene-item"
      type="button" aria-pressed="false" data-scene="${item.id}">
      <span>${item.page}</span><strong>${item.title}</strong>
    </button>`).join('')}</div>`).join('')
  sceneMenu.innerHTML = groups.map(group => `<optgroup label="${group}">
    ${noticeScenes.filter(item => item.group === group).map(item =>
      `<option value="${item.id}">${item.page} · ${item.title}</option>`).join('')}</optgroup>`).join('')
  carousel.innerHTML = noticeStyles.map(({ id, label }, index) =>
    `<section data-variant="${label}" data-style="${id}" aria-label="${label}"${index === styleIndex ? '' : ' hidden'}></section>`).join('')
  const stages = [...carousel.querySelectorAll('[data-style]')]

  if (dock) {
    dock.querySelector('[data-style-options]').innerHTML = noticeStyles.map(({ label }, index) =>
      `<button type="button" data-style-index="${index}" aria-pressed="false">${label}</button>`).join('')
  }

  function updateAddress() {
    if (!dock) return
    const url = new URL(window.location.href)
    url.searchParams.set('scene', scene.id)
    url.searchParams.set('variant', noticeStyles[styleIndex].id)
    url.hash = ''
    try {
      history.replaceState(null, '', url.href)
    } catch {
      const stateHash = new URLSearchParams({ scene: scene.id, variant: noticeStyles[styleIndex].id })
      history.replaceState(null, '', '#' + stateHash)
    }
  }

  function renderScreens() {
    stages.forEach((stage, index) => {
      const style = noticeStyles[index].id
      const notice = (extraClass = '', options) => renderNotice(scene, style, extraClass, options)
      stage.innerHTML = screens[scene.id]({ style, phase, scene, notice })
    })
  }

  function renderScene() {
    root.querySelector('[data-location]').textContent = scene.group + ' / ' + scene.page
    root.querySelector('[data-scene-title]').textContent = scene.title
    root.querySelector('[data-rationale]').textContent = scene.rationale
    const recommended = noticeStyles.find(({ id }) => id === scene.recommend)
    root.querySelector('[data-recommendation]').textContent = '推荐「' + recommended.label + '」'
    sceneNav.querySelectorAll('[data-scene]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.scene === scene.id))
    })
    sceneMenu.value = scene.id
    renderScreens()
  }

  function selectScene(id) {
    clearTimeout(transition)
    scene = noticeScenes.find(item => item.id === id)
    phase = 'start'
    announcement.textContent = ''
    renderScene()
    updateAddress()
  }

  function selectStyle(index) {
    styleIndex = (index + noticeStyles.length) % noticeStyles.length
    stages.forEach((stage, offset) => { stage.hidden = offset !== styleIndex })
    dock.querySelectorAll('[data-style-index]').forEach(button => {
      button.setAttribute('aria-pressed', String(Number(button.dataset.styleIndex) === styleIndex))
    })
    updateAddress()
  }

  function refreshPreview(message, previousAction) {
    const focusWasInPreview = Boolean(document.activeElement?.closest('[data-style]'))
    renderScreens()
    announcement.textContent = message
    if (!focusWasInPreview) return
    const visible = stages.find(stage => !stage.hidden)
    const next = visible.querySelector(`[data-demo="${previousAction}"]`) || visible.querySelector('[data-demo]')
    ;(next || reset).focus({ preventScroll: true })
  }

  function performDemo(action) {
    const nextPhase = {
      add: 'start', remove: 'removed', dismiss: 'dismissed', back: 'start',
      scores: 'scores', mastery: 'mastery', advance: 'done',
    }
    const eventText = {
      add: '已加入示例题。', remove: '已移出示例题。', dismiss: '轻提示已关闭。',
    }
    if (action === 'advance' && ['matching', 'preflight', 'save', 'backup'].includes(scene.id)) {
      phase = 'waiting'
      refreshPreview('', action)
      transition = setTimeout(() => {
        phase = 'done'
        refreshPreview(scene.resolved, action)
      }, 620)
      return
    }
    phase = nextPhase[action]
    refreshPreview(eventText[action] || (action === 'advance' ? scene.resolved : '') || '', action)
  }

  root.addEventListener('click', event => {
    const sceneButton = event.target.closest('[data-scene]')
    const styleButton = event.target.closest('[data-style-index]')
    const arrow = event.target.closest('[data-step]')
    const action = event.target.closest('[data-demo]')
    if (sceneButton) selectScene(sceneButton.dataset.scene)
    else if (styleButton) selectStyle(Number(styleButton.dataset.styleIndex))
    else if (arrow) selectStyle(styleIndex + Number(arrow.dataset.step))
    else if (event.target.closest('[data-reset]')) selectScene(scene.id)
    else if (action) performDemo(action.dataset.demo)
  })
  sceneMenu.addEventListener('change', () => selectScene(sceneMenu.value))

  document.addEventListener('keydown', event => {
    const openDetails = stages.find(stage => !stage.hidden)?.querySelector('.notice-disclosure[open]')
    if (event.key === 'Escape' && openDetails) {
      openDetails.open = false
      openDetails.querySelector('summary').focus()
    }
    if (!dock || event.altKey || event.ctrlKey || event.metaKey ||
        event.target.closest('input, select, textarea, [contenteditable]')) return
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault()
      selectStyle(styleIndex + (event.key === 'ArrowLeft' ? -1 : 1))
    }
  })

  renderScene()
  if (dock) selectStyle(styleIndex)

  if (!dock && globalThis.Tweak) {
    const options = { width: 470 }
    const stage = stages.find(item => item.dataset.style === 'card')
    const tweak = new Tweak({
      container: stage,
      onChange: () => stage.style.setProperty('--notice-card-width', options.width + 'px'),
    })
    tweak.addSlider(options, 'width', { label: '短卡最大宽度', min: 280, max: 600, step: 10, unit: 'px' })
  }
})()
