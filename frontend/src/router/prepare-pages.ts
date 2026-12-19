import type { Router } from 'vue-router'
import { useSessionStore } from '../stores/session'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useResultsCenterStore } from '../stores/results-center'
import { useQuestionBankStore } from '../stores/question-bank'
import { readFindings } from '../components/results-center/class-analysis-cache'
import { overviewStats } from '../components/results-center/overview-stats'
import { defaultComparison } from '../components/results-center/results-overview'
import { loadComparisonResults } from '../components/results-center/comparison-results-cache'
import { overviewRead, diagnosisRead, questionRead, causeRead, paperRead, lessonRead, rateCompare } from '../components/results-center/entry-reads'
import { basketRead } from '../components/question-assembly/entry-reads'
import { defaultTagQuery, tagQuestions, tagFacets, catalogRead, prepareProcessing } from '../components/question-bank/entry-reads'

type Read = () => Promise<unknown>

// 不挂载隐藏页面，不启动编辑、同步或导出。失败时路由仍可正常重试。
export async function preparePageModules(stillHome: () => boolean) {
  const pages = [
    () => import('../components/question-assembly/PrintWorkspace.vue'),
    () => import('../components/results-center/ReviewLessonWorkspace.vue'),
  ]
  for (const load of pages) {
    if (!stillHome()) return
    await load().catch(() => {})
  }
}

// 只处理要进入的页面。页面自己的读取随时可以先执行，无须等待队列。
export function preparePages(router: Router, signal: AbortSignal, path: string) {
  const sessions = useSessionStore()
  const curriculum = useCurriculumScopeStore()
  const selected = sessions.currentSession
  const exam = path === '/results' && selected?.has_results !== false && selected?.grading_state !== 'running'
    ? selected : null
  const volume = curriculum.selectedVolumeId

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
  if (path === '/question-bank' && volume) {
    const bank = useQuestionBankStore()
    const filters = defaultTagQuery(volume)
    work.push(
      () => bank.loadChapterExamProfile(volume),
      () => bank.loadSkillIndex(volume),
      () => tagQuestions.prepare(filters),
      () => tagFacets.prepare(filters),
      () => bank.loadEntranceProfile(volume),
    )
  }
  if (path === '/question-assembly') {
    work.push(() => basketRead.prepare())
  }
  if (exam) {
    const id = exam.id
    const previous = defaultComparison(exam, sessions.sessions)
    if (previous) work.push(() => loadComparisonResults(previous.id))
    work.push(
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
  if (path === '/question-bank') {
    work.push(() => catalogRead.prepare(), () => prepareProcessing(signal))
  }

  // 进入目标页后由该页接手，避免讲评、错因等后台请求与刚打开的总览争用连接。
  async function run() {
    while (work.length && !signal.aborted && !document.hidden && router.currentRoute.value.path === '/workbench') {
      try { await work.shift()!() } catch { /* 当前页自行读取并提供重试。 */ }
    }
  }
  void run()
  void run()
}
