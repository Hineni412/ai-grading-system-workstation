import { watch } from 'vue'
import { loadRouteLocation, type Router } from 'vue-router'
import { onRemoteApiDataWritten } from '../api/client'
import { discardEntryReads } from '../api/entry-read'
import { subscribeTaskUpdates } from '../api/jobs'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useJobStore } from '../stores/jobs'
import { useSessionStore } from '../stores/session'
import { reviewRouteDefinition, scoreImportRouteDefinition } from '../navigation'
import { resolveNavigationTarget } from '../components/shell/navigation-target'

// 所有预读共用这次考试、学期和任务范围。先监听失效，再发起第一个请求。
function watchReadScope() {
  const sessions = useSessionStore()
  const curriculum = useCurriculumScopeStore()
  const controller = new AbortController()
  const { signal } = controller
  const stop = () => controller.abort()
  const stopScope = watch([() => sessions.selectedSessionId, () => curriculum.selectedVolumeId], stop, { flush: 'sync' })
  const stopRemote = onRemoteApiDataWritten(stop)
  const stopTasks = subscribeTaskUpdates(changes => { if (changes?.length) stop() }, stop)
  window.addEventListener('api-data-written', stop)
  window.addEventListener('pagehide', stop)
  const expire = setTimeout(stop, 45_000)
  signal.addEventListener('abort', () => {
    clearTimeout(expire)
    discardEntryReads()
    stopRemote()
    stopTasks()
    stopScope()
    window.removeEventListener('api-data-written', stop)
    window.removeEventListener('pagehide', stop)
  }, { once: true })
  return signal
}

// 链接收到鼠标或键盘焦点后，才为对应的页面安排数据读取。
const destinations = new WeakMap<Router, { signal: AbortSignal; paths: Set<string> }>()
export function prepareDestination(router: Router, path: string) {
  if (router.currentRoute.value.path !== '/workbench' || document.hidden
    || !['/results', '/question-bank', '/question-assembly'].includes(path)
    || [...useJobStore().references.values()].some(job => !job.terminal)) return
  let scope = destinations.get(router)
  if (!scope || scope.signal.aborted) {
    scope = { signal: watchReadScope(), paths: new Set() }
    destinations.set(router, scope)
  }
  if (scope.paths.has(path)) return
  scope.paths.add(path)
  const { signal } = scope
  void import('./prepare-pages').then(({ preparePages }) => {
    if (!signal.aborted) preparePages(router, signal, path)
  }).catch(() => {})
}

// 空闲时只准备页面代码，工作台不读取其他页面的题库或成绩分析。
const prepared = new WeakSet<Router>()
export function scheduleWarmup(router: Router, coreOnly = false) {
  if (prepared.has(router)) return
  const home = () => router.currentRoute.value.path === '/workbench' && !document.hidden
  const idle = () => new Promise<void>(resolve => {
    if (window.requestIdleCallback) window.requestIdleCallback(() => resolve(), { timeout: 350 })
    else setTimeout(resolve, 40)
  })
  async function start() {
    if (!home() || prepared.has(router)) return
    prepared.add(router)
    const session = useSessionStore().currentSession
    // 只准备考试配置的页面代码，进入时才读取当前考试的数据。
    void loadRouteLocation(router.resolve('/sessions')).catch(() => {})
    const target = loadRouteLocation(router.resolve('/results')).catch(() => {})
    if (coreOnly) return

    // 以下只准备其他页面的模块，不挂载页面或写入草稿。
    const paths: string[] = []
    await target
    if (session) {
      const page = session.kind === 'zhixue_import' ? scoreImportRouteDefinition : reviewRouteDefinition
      paths.push(resolveNavigationTarget(page, session.id), reviewRouteDefinition.path)
    }
    paths.push('/question-bank', '/question-assembly')
    for (const path of new Set(paths)) {
      await idle()
      if (!home()) return
      await loadRouteLocation(router.resolve(path)).catch(() => {})
    }
    await idle()
    if (home()) {
      const { preparePageModules } = await import('./prepare-pages')
      await preparePageModules(home)
    }
  }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    void idle().then(start).catch(() => {})
  }))
}
