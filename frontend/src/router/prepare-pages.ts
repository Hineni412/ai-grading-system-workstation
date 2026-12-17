import { watch } from 'vue'
import type { Router } from 'vue-router'
import { onRemoteApiDataWritten } from '../api/client'
import { discardEntryReads } from '../api/entry-read'
import { subscribeTaskUpdates } from '../api/jobs'
import { useSessionStore } from '../stores/session'
import { useJobStore } from '../stores/jobs'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useResultsCenterStore } from '../stores/results-center'
import { useQuestionBankStore } from '../stores/question-bank'
import { readFindings } from '../components/results-center/class-analysis-cache'
import { overviewStats } from '../components/results-center/overview-stats'
import { defaultComparison } from '../components/results-center/results-overview'
import { loadComparisonResults } from '../components/results-center/comparison-results-cache'
import { overviewRead, diagnosisRead, questionRead, causeRead, paperRead, lessonRead, rateCompare } from '../components/results-center/entry-reads'
import { basketRead, rosterRead, examRead } from '../components/question-assembly/entry-reads'
import { defaultTagQuery, tagQuestions, tagFacets, catalogRead, classificationRead, prepareProcessing } from '../components/question-bank/entry-reads'

type Read = () => Promise<unknown>

// 不挂载隐藏页面，不启动编辑、同步或导出。失败时路由仍可正常重试。
export async function preparePageModules(stillHome: () => boolean) {
  const pages = [
    () => import('../components/question-assembly/AssemblyAssistantPanel.vue'),
    () => import('../components/results-center/ReviewLessonWorkspace.vue'),
    () => import('../components/question-bank/AssemblyEditorWorkspace.vue'),
  ]
  for (const load of pages) {
    if (!stillHome()) return
    await load().catch(() => {})
  }
}

// 仅在首页首次显示后准备默认范围。页面自己的读取随时可以先执行，无须等待队列。
export function preparePages(router: Router, scoresOnly = false) {
  if ([...useJobStore().references.values()].some(job => !job.terminal)) return
  const sessions = useSessionStore()
  const curriculum = useCurriculumScopeStore()
  const selected = sessions.currentSession
  const exam = selected?.has_results !== false && selected?.grading_state !== 'running' ? selected : null
  const volume = curriculum.selectedVolumeId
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

  const work: Read[] = []
  if (exam) {
    const id = exam.id
    const scores = useResultsCenterStore()
    work.push(
      async () => {
        await scores.ensure(id)
        const data = scores.results
        if (!data || data.session_id !== id || signal.aborted) return
        const stats = overviewStats(data)
        stats.rate(null)
        stats.structure(null)
        void stats.items
        void stats.ranks
        for (const key of stats.classes) stats.rate(key)
      },
      () => overviewRead.prepare(id, ''),
    )
  }
  if (!scoresOnly && volume) {
    const bank = useQuestionBankStore()
    const filters = defaultTagQuery(volume)
    work.push(
      () => bank.loadChapterExamProfile(volume),
      async () => {
        const classes = await rosterRead.prepare()
        if (classes.length && !signal.aborted) await examRead.prepare(classes, volume)
      },
      () => basketRead.prepare(),
      () => bank.loadSkillIndex(volume),
      () => tagQuestions.prepare(filters),
      () => tagFacets.prepare(filters),
      () => bank.loadEntranceProfile(volume),
    )
  } else if (!scoresOnly) work.push(() => basketRead.prepare())
  if (exam) {
    const id = exam.id
    const previous = defaultComparison(exam, sessions.sessions)
    if (previous) work.push(() => loadComparisonResults(previous.id))
    if (!scoresOnly) work.push(
      () => readFindings(id, null, useResultsCenterStore().analysisRevision),
      async () => {
        const response = await diagnosisRead.prepare(id, '')
        const first = response.data?.questions.slice().sort(rateCompare)[0]
        if (first && !signal.aborted) await questionRead.prepare(id, '', first.question_id, exam.kind === 'zhixue_import')
      },
      () => causeRead.prepare({ session: id, className: '', limit: 3 }),
      () => paperRead.prepare(id),
      () => lessonRead.prepare(id, ''),
    )
  }
  if (!scoresOnly) work.push(() => catalogRead.prepare(), () => classificationRead.prepare(0), () => prepareProcessing(signal))

  // 为点击和正在运行的任务留出连接。切到阅卷等其他工作时不再发起新的后台读取。
  async function run() {
    while (work.length && !signal.aborted && !document.hidden
      && ['/workbench', '/results', '/question-assembly', '/question-bank'].includes(router.currentRoute.value.path)) {
      try { await work.shift()!() } catch { /* 当前页自行读取并提供重试。 */ }
    }
  }
  void run()
  void run()
}
