const variants = [
  { key: 'A', name: '右侧抽屉' },
  { key: 'B', name: '卡内切换' },
  { key: 'C', name: '题面与失分并排' },
]
const requestedVariant = new URLSearchParams(location.search).get('variant')
let activeVariant = variants.findIndex(variant => variant.key === requestedVariant)
if (activeVariant === -1) activeVariant = 0

let activeQuestion = 0
let activeTab = 'summary'
const basket = new Set()
const card = document.querySelector('#source-card')
const related = document.querySelector('.related-line')
const relatedMore = document.querySelector('#related-more')
const drawer = document.querySelector('#question-drawer')
const drawerReader = document.querySelector('#drawer-reader')
const answerDialog = document.querySelector('#answer-dialog')
const matchingBody = document.querySelector('.matching-body')

const sourceLabel = question => `${question.exam} · ${question.item}`
const icon = name => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`

function rates(question) {
  return `
    <div class="rates">
      <dl class="total-rate"><dt>合计得分率</dt><dd>${question.rate}%</dd></dl>
      <dl class="class-rates">${question.classes.map(([name, value, count]) => `
        <div><dt>${name}</dt><dd><b>${value}%</b><small>${count} 人</small></dd></div>`).join('')}
      </dl>
    </div>`
}

function causes(question) {
  if (!question.causes) return '<p class="muted">暂无可用错因分类</p>'
  return `
    <div class="causes">
      <h4 class="cause-label">错因分布</h4>
      <div class="cause-stack" aria-hidden="true">${question.causes.map(([, count, color]) =>
        `<span style="flex:${count};--cause-color:var(--color-${color})"></span>`).join('')}</div>
      <ul class="legend">${question.causes.map(([name, count, color]) => `
        <li><span class="cause-key" style="--cause-color:var(--color-${color})" aria-hidden="true"></span>${name} <strong>${count}</strong> 人</li>`).join('')}</ul>
      ${question.review ? `<div class="cause-audit muted">待复核 ${question.review} 人</div>` : ''}
    </div>`
}

function summary(question) {
  return `<div class="source-summary">${rates(question)}${causes(question)}</div>`
}

function tabs(question) {
  const reading = activeTab === 'paper'
  return `
    <div class="card-tabs" role="tablist" aria-label="原题卡内容">
      <button type="button" role="tab" id="summary-tab" data-tab="summary" aria-selected="${!reading}" tabindex="${reading ? -1 : 0}" aria-controls="summary-pane">失分情况</button>
      <button type="button" role="tab" id="paper-tab" data-tab="paper" aria-selected="${reading}" tabindex="${reading ? 0 : -1}" aria-controls="paper-pane">${icon('book')}完整原题</button>
    </div>
    <div class="tab-content" id="summary-pane" role="tabpanel" aria-labelledby="summary-tab" ${reading ? 'hidden' : ''}>${summary(question)}</div>
    <div class="tab-reading" id="paper-pane" role="tabpanel" tabindex="0" aria-labelledby="paper-tab" ${reading ? '' : 'hidden'}>${questionPaper(question)}</div>`
}

function split(question) {
  return `
    <div class="split-body">
      <section class="split-question">
        <h4>完整原题</h4>
        <div class="split-reader" role="region" tabindex="0" aria-label="完整原题">${questionPaper(question)}</div>
      </section>
      ${summary(question)}
    </div>`
}

function renderCard() {
  const question = examExamples[activeQuestion]
  const key = variants[activeVariant].key
  const readButton = key === 'A' ? `<button class="button read-button" type="button" id="read-original" aria-haspopup="dialog">${icon('book')}查看完整原题${icon('right')}</button>` : ''
  const activity = question.recent
    ? '<span class="recent">近期已做，不重复出</span>'
    : `<button class="button secondary" type="button" data-add="original-${activeQuestion}">加入原题</button>`
  const content = key === 'A' ? summary(question) : key === 'B' ? tabs(question) : split(question)
  card.innerHTML = `
    <article class="source-card" aria-labelledby="source-title">
      <header class="source-head">
        <div class="source-id"><h4 id="source-title">${sourceLabel(question)}</h4><span class="muted">${question.kind} · ${question.points} 分</span></div>
        ${readButton}
      </header>
      ${content}
      <footer class="source-footer">
        ${question.advice ? `<p class="advice">${question.advice}</p>` : ''}
        ${activity}
      </footer>
    </article>`
  drawQuestionDiagram(card)
  renderBasket()
}

function selectTab(tab) {
  activeTab = tab.dataset.tab
  for (const button of card.querySelectorAll('[role="tab"]')) {
    const selected = button === tab
    button.setAttribute('aria-selected', selected)
    button.tabIndex = selected ? 0 : -1
    document.getElementById(button.getAttribute('aria-controls')).hidden = !selected
  }
}

function relatedChoice(question, index) {
  return `<button type="button" class="related-choice" data-question="${index}" aria-pressed="${index === activeQuestion}">${question.exam} ${question.item}<b>${question.rate}%</b></button>`
}

document.querySelector('#related-choices').innerHTML = examExamples.slice(0, 3).map(relatedChoice).join('')
document.querySelector('#related-extras').innerHTML = relatedChoice(examExamples[3], 3)

function selectQuestion(button) {
  activeQuestion = Number(button.dataset.question)
  for (const choice of related.querySelectorAll('[data-question]')) {
    choice.setAttribute('aria-pressed', choice === button)
  }
  const moreLabel = relatedMore.querySelector('summary')
  const extraSelected = activeQuestion === 3
  const moreText = extraSelected ? sourceLabel(examExamples[3]) : '另 1 道'
  moreLabel.innerHTML = moreText + icon('down')
  moreLabel.classList.toggle('has-selection', extraSelected)
  if (relatedMore.open) {
    relatedMore.open = false
    if (relatedMore.contains(button)) moreLabel.focus({ preventScroll: true })
  }
  renderCard()
  matchingBody.scrollTop = 0
}

function renderBasket() {
  document.querySelector('#basket-count').textContent = `当前试卷篮 ${basket.size} 题`
  for (const button of document.querySelectorAll('[data-add]')) {
    const isOriginal = button.dataset.add.startsWith('original')
    const added = basket.has(button.dataset.add)
    button.disabled = added
    button.textContent = isOriginal ? (added ? '原题已加入' : '加入原题') : (added ? '已加入' : '加入')
  }
}

function renderVariant() {
  const { key, name } = variants[activeVariant]
  document.querySelector('#variant-name').textContent = `${key} · ${name}`
  renderCard()
}

function changeVariant(step) {
  activeVariant = (activeVariant + step + variants.length) % variants.length
  activeTab = 'summary'
  const url = new URL(location.href)
  url.searchParams.set('variant', variants[activeVariant].key)
  history.replaceState(null, '', url)
  renderVariant()
  matchingBody.scrollTop = 0
}

let dialogOpener = null
function showDrawer(opener) {
  const question = examExamples[activeQuestion]
  dialogOpener = opener
  document.querySelector('#drawer-source').textContent = sourceLabel(question)
  drawerReader.innerHTML = questionPaper(question)
  drawQuestionDiagram(drawerReader)
  drawer.showModal()
  drawerReader.scrollTop = 0
}

function showAnswer(opener) {
  const { title, text } = candidateAnswers[opener.dataset.answer]
  dialogOpener = opener
  document.querySelector('#answer-source').textContent = title
  document.querySelector('#answer-copy').innerHTML = text.map(paragraph => `<p>${paragraph}</p>`).join('')
  answerDialog.showModal()
}

for (const dialog of [drawer, answerDialog]) {
  dialog.addEventListener('close', () => dialogOpener?.focus({ preventScroll: true }))
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return
    const { left, right, top, bottom } = dialog.getBoundingClientRect()
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close()
  })
}

document.querySelector('#previous-variant').addEventListener('click', () => changeVariant(-1))
document.querySelector('#next-variant').addEventListener('click', () => changeVariant(1))
document.addEventListener('click', event => {
  const target = event.target
  const choice = target.closest('[data-question]')
  if (choice) selectQuestion(choice)
  if (!relatedMore.contains(target)) relatedMore.open = false
  const tab = target.closest('[data-tab]')
  if (tab) selectTab(tab)
  const openOriginal = target.closest('#read-original')
  if (openOriginal) showDrawer(openOriginal)
  const openAnswer = target.closest('[data-answer]')
  if (openAnswer) showAnswer(openAnswer)
  const add = target.closest('[data-add]')
  if (add) {
    basket.add(add.dataset.add)
    renderBasket()
  }
})

document.addEventListener('keydown', event => {
  if (drawer.open || answerDialog.open || event.altKey || event.ctrlKey || event.metaKey) return
  if (event.key === 'Escape' && relatedMore.open) {
    relatedMore.open = false
    relatedMore.querySelector('summary').focus()
    return
  }
  const tabsRow = event.target.closest('[role="tablist"]')
  if (tabsRow && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
    const tabs = [...tabsRow.querySelectorAll('[role="tab"]')]
    const tab = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs[1] : tabs.find(item => item !== event.target)
    event.preventDefault()
    selectTab(tab)
    tab.focus()
    return
  }
  if (event.target.closest('input, textarea, select, [contenteditable]')) return
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault()
    changeVariant(event.key === 'ArrowLeft' ? -1 : 1)
  }
})

renderVariant()
