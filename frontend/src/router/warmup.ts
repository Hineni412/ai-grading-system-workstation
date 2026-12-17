import { loadRouteLocation, type Router } from 'vue-router'
import { useSessionStore } from '../stores/session'
import { reviewRouteDefinition, scoreImportRouteDefinition } from '../navigation'
import { resolveNavigationTarget } from '../components/shell/navigation-target'

// 先绘制工作台。悬停或实际点击时，导航仍然直接加载目标页面。
const prepared = new WeakSet<Router>()
export function scheduleWarmup(router: Router, scoresOnly = false) {
  if (prepared.has(router)) return
  const home = () => router.currentRoute.value.path === '/workbench' && !document.hidden
  const idle = () => new Promise<void>(resolve => {
    if (window.requestIdleCallback) window.requestIdleCallback(() => resolve(), { timeout: 350 })
    else setTimeout(resolve, 40)
  })
  async function start() {
    if (!home()) return
    const target = loadRouteLocation(router.resolve('/results')).catch(() => {})
    const { preparePages, preparePageModules } = await import('./prepare-pages')
    if (!home()) return
    if (prepared.has(router)) return
    prepared.add(router)
    preparePages(router, scoresOnly)
    if (scoresOnly) return

    // 只准备模块，不挂载页面，不获取答卷、编辑数据或写入草稿。
    const session = useSessionStore().currentSession
    const paths = ['/sessions']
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
    if (home()) await preparePageModules(home)
  }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    void start().catch(() => {})
  }))
}
