import { fetchInitialWorkbench, type InitialWorkbench } from './initial-workbench'
import { buildExamSteps, buildTodoRows, examHasResults, recentExamActions, workbenchGreeting } from './workbench-home'
import { formatSessionDate } from '../../lib/session-date'
import art from '../../assets/workbench-review.svg?inline'
import logo from '../../assets/brand-mark.svg?inline'
import style from './entry.css?inline'

interface WorkbenchEntry {
  volume: string | null
  read: Promise<InitialWorkbench | null>
  frame: Promise<void>
  current: () => boolean
  finish: (accepted: boolean) => void
}

declare global {
  interface Window {
    startWorkbench?: (path: string, sidebar: () => void) => void
    workbenchEntry?: WorkbenchEntry
  }
}

// 此入口在 Vue 之前执行。只向当前文档传递一次本次导航的读取，不存储考试内容。
window.startWorkbench = (path, sidebar) => {
  const params = new URL(path, location.origin).searchParams
  const id = Number(params.get('session_id'))
  const volume = params.get('curriculum_volume_id')
  const controller = new AbortController()
  const { signal } = controller
  let view: HTMLElement | undefined
  let channel: BroadcastChannel | undefined
  let intent: string | undefined
  const current = () => {
    try {
      return !signal.aborted && ['/', '/workbench'].includes(location.pathname)
        && Number(localStorage.getItem('ai-grading:selected-session:v1')) === id
        && (localStorage.getItem('ai-grading:curriculum-scope:v1')?.trim() || null) === volume
    } catch { return false }
  }
  function cancel() {
    controller.abort()
    channel?.close()
    view?.remove()
    view = undefined
  }
  for (const event of ['api-data-written', 'pagehide']) {
    window.addEventListener(event, cancel, { signal })
  }
  window.addEventListener('storage', event => {
    if (!event.key || ['ai-grading:selected-session:v1', 'ai-grading:curriculum-scope:v1'].includes(event.key)) cancel()
  }, { signal })
  try {
    channel = new BroadcastChannel('ai-grading:api-data-written')
    channel.onmessage = cancel
  } catch { /* 受限环境仍通过选择和本窗口的写入事件核对。 */ }

  const read = fetchInitialWorkbench(path, signal).then(data => {
    if (!current()) return null
    const app = document.getElementById('app')
    if (app && !app.hasChildNodes() && !app.hasAttribute('data-v-app')) {
      try {
        view = render(data, target => { intent = target })
        app.append(view)
      } catch { /* 轻量视图失败时仍交给完整工作台呈现。 */ }
    }
    if (window.workbenchEntry) sidebar()
    return data
  }).catch(() => null)
  // 让浏览器先绘制首屏。慢接口和后台窗口最多占用启动预算中的 52 毫秒。
  const frame = new Promise<void>(resolve => {
    const limit = setTimeout(resolve, 52)
    void read.then(() => {
      if (!view?.isConnected) {
        clearTimeout(limit)
        return resolve()
      }
      requestAnimationFrame(() => requestAnimationFrame(() => {
        clearTimeout(limit)
        resolve()
      }))
    })
  })
  window.workbenchEntry = {
    volume, read, frame, current,
    finish(accepted) {
      // 只在同一考试、同一学期接管后处理最后一次点击。继续走原有的按钮和路由守卫。
      const target = accepted && intent && current() ? document.getElementById(intent) : null
      cancel()
      this.read = Promise.resolve(null)
      target?.click()
    },
  }
}

function render({ id, reads }: InitialWorkbench, choose: (target: string) => void) {
  const { overview, readiness, analysis } = reads
  const { current_session: exam, progress, review, recent_sessions: items } = overview
  if (!exam || !progress || !review) throw new Error('考试进度不完整')
  const input = { sessionId: id, overview, readiness, analysis, jobs: [] }
  const steps = buildExamSteps(input)
  const next = steps.find(step => step.status !== 'done')
  const task = buildTodoRows(input).need.find(row => row.group === 'exam' && row.id !== 'bank')
  const scores = examHasResults(exam, progress)
  const imported = exam.kind === 'zhixue_import'
  const reviewing = task?.id === 'review'

  // 动态文本（含考试名）只通过 textContent 写入。
  function add<K extends keyof HTMLElementTagNameMap>(parent: HTMLElement, tag: K, text = '', className = '') {
    const node = document.createElement(tag)
    if (text) node.textContent = text
    if (className) node.className = className
    parent.append(node)
    return node
  }
  function button(parent: HTMLElement, text: string, target: string, className = '') {
    const node = add(parent, 'button', text, className)
    node.type = 'button'
    node.onclick = () => choose(target)
    return node
  }
  const root = document.createElement('section')
  root.id = 'workbench-entry'
  add(root, 'style', style)
  const rail = add(root, 'div', '', 'rail')
  const mark = add(rail, 'img')
  mark.alt = ''
  mark.decoding = 'async'
  const header = add(root, 'header')
  add(header, 'strong', '工作台')
  add(header, 'span', workbenchGreeting())
  button(header, '导入已有考试', 'workbench-import')
  button(header, '新建考试', 'workbench-new')
  const grid = add(root, 'div', '', 'grid')
  const hero = add(grid, 'section', '', 'hero')
  const title = add(hero, 'div', '', 'title')
  add(title, 'span', reviewing ? '待复核' : task?.module ?? '当前考试')
  button(title, exam.name, 'workbench-picker').setAttribute('elementtiming', 'workbench-first-exam')
  const copy = add(hero, 'div', '', 'copy')
  const heading = add(copy, 'h2')
  if (reviewing) {
    add(heading, 'em', String(review.item_count))
    heading.append(' 项评分待复核')
    add(copy, 'p', `${progress.graded_papers} 份答卷已批改，涉及 ${review.question_count} 道待复核题。`)
  } else {
    heading.textContent = task?.title ?? (scores ? (imported ? '智学网成绩' : '考试成绩') : next?.label ?? exam.name)
    add(copy, 'p', task?.fact ?? (imported ? `${progress.matched_papers} 名学生已导入`
      : `${progress.graded_papers} 份答卷已批改 · 共 ${progress.total_papers} 份答卷`))
  }
  const image = add(hero, 'img')
  image.alt = ''
  image.decoding = 'async'
  requestAnimationFrame(() => {
    setTimeout(() => {
      if (!root.isConnected) return
      mark.src = logo
      image.src = art
    }, 0)
  })
  const actions = add(hero, 'footer')
  if (task) button(actions, task.action, 'workbench-open-' + task.id)
  if (scores) button(actions, '查看成绩', 'workbench-results')

  const panel = add(grid, 'section', '', 'recent')
  add(panel, 'h2', '最近考试')
  add(panel, 'small', items.length + ' 场')
  button(panel, '切换考试 ⌄', 'workbench-picker')
  const table = add(panel, 'table')
  const head = table.createTHead().insertRow()
  const kinds = new Set(items.map(row => row.session.kind))
  const quantity = kinds.size > 1 ? '答卷/人数' : kinds.has('zhixue_import') ? '导入人数' : '答卷'
  for (const label of ['考试', '创建日期', quantity, '进度', '操作']) add(head, 'th', label)
  const body = table.createTBody()
  items.forEach((item, index) => {
    const { session, progress: p } = item
    const row = body.insertRow()
    const name = row.insertCell()
    if (session.id === id) {
      row.className = 'current'
      add(name, 'small', '当前')
    }
    const open = button(name, session.name, 'workbench-exam-' + session.id)
    if (!index) open.setAttribute('elementtiming', 'workbench-first-recent')
    row.insertCell().textContent = formatSessionDate(session.created_at)
    const imported = session.kind === 'zhixue_import'
    row.insertCell().textContent = imported ? p.matched_papers + ' 人' : p.total_papers + ' 份'
    row.insertCell().textContent = recentExamActions(item).map(action => action.fact).join(' · ')
      || (imported ? (p.matched_papers ? '已导入' : '未导入成绩') : p.total_papers ? p.graded_papers + ' 份已批改' : '未上传答卷')
    const action = row.insertCell()
    if (examHasResults(session, p)) button(action, '看成绩 ›', 'workbench-next-' + session.id)
  })

  const side = add(grid, 'section', '', 'side')
  add(side, 'strong', '当前考试')
  add(side, 'h2', exam.name)
  const date = formatSessionDate(imported && exam.exam_date ? exam.exam_date : exam.created_at)
  const when = date && date + (imported && exam.exam_date ? '考试' : '创建')
  add(side, 'small', [when, imported ? '智学网成绩' : progress.total_papers + ' 份答卷'].filter(Boolean).join(' · '))
  for (const step of steps) {
    const line = add(side, 'div', step.label, step.status)
    add(line, 'span', step.hint)
  }
  return root
}
