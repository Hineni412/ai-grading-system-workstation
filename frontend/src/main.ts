import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'

import App from './App.vue'
import { createAppRouter } from './router'
import { useSessionStore } from './stores/session'
import { useCurriculumScopeStore } from './stores/curriculum-scope'
import { useJobStore } from './stores/jobs'
import { useResultsCenterStore } from './stores/results-center'
import { initialWorkbenchKey, type InitialWorkbench } from './components/workbench/initial-workbench'
import { fetchSessions } from './api/sessions'
import 'tdesign-vue-next/es/style/index.css'
import './styles/tokens.css'
import './styles/tdesign-theme.css'
import './styles/base.css'
import './styles/app-shell.css'
import './styles/file-center.css'
import './styles/results-center.css'
import './styles/ui-effects.css'
import './styles/tailwind.css'
import './styles/tdesign-navigation.css'
import '../../backend/step-annotations.css'
import './styles/yuezhi-theme.css'
import './styles/yuezhi-pages.css'
import './styles/yuezhi-shared.css'
import './styles/yuezhi-exam.css'
import './styles/yuezhi-review.css'
import './styles/yuezhi-preparation.css'
import './styles/yuezhi-analysis.css'
import './styles/yuezhi-system.css'
import './styles/reading.css'
import './styles/yuezhi-charts.css'
import './styles/roles.css'
import './styles/question-cards.css'

const app = createApp(App)
const pinia = createPinia()
const router = createAppRouter()

app.use(pinia)

let mounted = false
function mount() {
  if (mounted) return
  mounted = true
  app.mount('#app')
}
function enterWorkbench(entry: NonNullable<Window['workbenchEntry']>) {
  const sessions = useSessionStore(pinia)
  const scope = useCurriculumScopeStore(pinia)
  let first: InitialWorkbench | undefined
  let accepted = false
  app.provide(initialWorkbenchKey, () => {
    const data = first
    first = undefined
    if (!data || !entry.current() || data.id !== sessions.selectedSessionId
      || data.volume !== scope.selectedVolumeId) return
    accepted = true
    return data
  })
  const loading = sessions.initializeOnce(async () => {
    const data = await entry.read
    if (data && entry.current()) {
      first = data
      return data.sessions
    }
    // 旧服务或某一模块不可用时，分别读取并保留各自的错误和重试按钮。
    return fetchSessions()
  })
  const jobs = useJobStore(pinia).initialize()
  const catalog = scope.initialize()
  // 只有曾选定学期时，才需要等教材目录核对范围。未筛选时目录在侧栏独立更新。
  const ready = entry.volume ? Promise.all([loading, catalog]) : loading
  // 侧栏和首屏数据并行，慢服务不阻塞其他导航。首次渲染后即释放未使用的内容。
  const removeGuard = router.beforeResolve(async to => {
    removeGuard()
    if (to.path === '/workbench') {
      await Promise.all([ready, Promise.race([jobs, new Promise(resolve => setTimeout(resolve, 400))])])
    }
  })
  // 本机数据已就绪时只挂载一次侧栏和首屏；接口较慢时先开放导航。
  const fallback = setTimeout(() => {
    // 目录或任务列表很慢时仍然开放侧栏，保留已显示的内容直到路由确认。
    const view = document.getElementById('workbench-entry')
    if (view) {
      view.classList.add('with-sidebar')
      document.body.append(view)
    }
    mount()
  }, 52)
  void router.isReady().then(() => {
    clearTimeout(fallback)
    mount()
    return nextTick()
  }).finally(() => {
    first = undefined
    entry.finish(accepted && router.currentRoute.value.path === '/workbench')
  })
}
if (location.pathname === '/results') {
  // 刷新后的考试选择、任务与成绩页代码并行，业务页仍要等待考试范围确认。
  const selected = useSessionStore(pinia)
  const scope = useCurriculumScopeStore(pinia)
  const scores = useResultsCenterStore(pinia)
  const summary = !location.search
    ? import('./components/results-center/entry-reads').catch(() => null) : null
  void Promise.all([selected.initializeOnce(), scope.initialize()]).then(() => {
    const exam = selected.currentSession
    if (location.pathname === '/results' && exam && selected.loadState === 'ready'
      && (!scope.selectedVolumeId || exam.curriculum_volume_id === scope.selectedVolumeId)) {
      void scores.ensure(exam.id)
      // 仅在直接打开总览时读取默认班级范围，不挡住明细或导出。
      const revision = scores.analysisRevision
      void summary?.then(reads => {
        if (reads && scores.analysisRevision === revision && selected.selectedSessionId === exam.id
          && location.pathname === '/results' && !location.search
          && ![...useJobStore(pinia).references.values()].some(job => !job.terminal)) {
          void reads.overviewRead.prepare(exam.id, '').catch(() => {})
        }
      })
    }
  })
  void useJobStore(pinia).initialize()
}
const entry = window.workbenchEntry
delete window.workbenchEntry
if (entry) enterWorkbench(entry)
app.use(router)
if (!entry) mount()
