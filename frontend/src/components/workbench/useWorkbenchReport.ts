import { computed, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { fetchReviewQuestions, type ReviewQuestionSummary } from '../../api/review'
import { fetchResultsCenter } from '../../api/results-center'
import { fetchWorkbenchFindings, type TrainingCheck } from '../../api/workbench'
import { useSessionStore } from '../../stores/session'
import { useResultsCenterStore } from '../../stores/results-center'
import { useWorkbenchStore } from '../../stores/workbench'
import { taskSessionId } from '../shell/task-center-format'
import { finishedExam, highlights, reportFor, type ExamReport, type Highlights } from './workbench-report'
import type { HomeInputs } from './workbench-home'
import { canReadScores, type InitialWorkbench } from './initial-workbench'

export function useWorkbenchReport(inputs: ComputedRef<HomeInputs>, fresh: ComputedRef<boolean>,
  restored?: { report: ExamReport; causes?: Highlights }, initial?: InitialWorkbench['reads']) {
  const sessions = useSessionStore()
  const scoresStore = useResultsCenterStore()
  const store = useWorkbenchStore()
  const overview = computed(() => fresh.value ? inputs.value.overview : null)
  const exam = computed(() => overview.value?.current_session)
  const busy = computed(() => inputs.value.jobs.some(job => taskSessionId(job) === inputs.value.sessionId
    && ['grading_run', 'grading', 'scan_analysis'].includes(job.job_type)))
  const finished = computed(() => {
    const session = exam.value, p = overview.value?.progress, r = overview.value?.review
    const issues = overview.value?.anomalies
    return !!(session && p && r && !busy.value && !issues?.failed_papers && !issues?.scan_issue_students
      && !issues?.unmatched_papers && finishedExam({ session, progress: p, review: r }))
  })
  const previous = computed(() => {
    const current = exam.value
    if (finished.value || !current?.curriculum_volume_id || !current.created_at) return
    return overview.value?.recent_sessions.filter(row => {
      const s = row.session
      return s.kind === 'scan' && s.curriculum_volume_id === current.curriculum_volume_id && s.created_at
        && (s.created_at < current.created_at! || (s.created_at === current.created_at && s.id < current.id))
        && finishedExam(row)
    }).sort((a, b) => b.session.created_at!.localeCompare(a.session.created_at!) || b.session.id - a.session.id)[0]?.session
  })
  const pending = shallowRef<ReviewQuestionSummary[]>([])
  const pendingIssue = ref(false)
  const report = shallowRef<ExamReport | undefined>(restored?.report)
  const causes = shallowRef<Highlights | undefined>(restored?.causes)
  const follow = shallowRef<TrainingCheck[]>([])
  const issue = ref('')
  const loading = ref(false)
  watch([overview, finished], ([home, done], _, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    pending.value = []
    pendingIssue.value = false
    const session = home?.current_session
    if (!session || session.id !== inputs.value.sessionId) return
    if (!done && home.review?.item_count) {
      const expected = home.review.item_count
      void fetchReviewQuestions(session.id, { signal, scope: 'ai_review' }).then(rows => {
        if (signal.aborted) return
        if (rows.reduce((total, q) => total + q.needs_review_count, 0) !== expected) {
          pendingIssue.value = true
          return
        }
        pending.value = rows.filter(q => q.needs_review_count).sort((a, b) => b.needs_review_count - a.needs_review_count)
      }).catch(() => { if (!signal.aborted) pendingIssue.value = true })
    }
  })

  // 已有完成信号就与概览并行读取。概览仍决定能否展示，以及是否应改读上一场。
  const source = computed(() => {
    if (overview.value) return finished.value ? exam.value : previous.value
    const selected = sessions.currentSession
    if (store.overviewState !== 'loading' || !selected || busy.value) return undefined
    return canReadScores(selected) ? selected : undefined
  })
  const priorExam = computed(() => !!previous.value)
  const request = [() => store.overviewGeneration, () => source.value?.id, () => source.value?.kind, priorExam] as const
  watch(request, ([, id, kind, prior], _, onCleanup) => {
    const first = prior ? undefined : initial
    initial = undefined
    report.value = undefined
    causes.value = undefined
    follow.value = []
    issue.value = ''
    loading.value = false
    if (!id) return
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    loading.value = true
    async function read(id: number, scan: boolean) {
      try {
        const findings = scan && !first?.findings ? fetchWorkbenchFindings(id, prior, signal).catch(() => null) : null
        // 首次进入与成绩中心共享同一次读取。手动刷新和上一场仍单独核对。
        let data = first?.results
        if (!first) {
          data = await fetchResultsCenter(id, signal)
        } else if (!data && await scoresStore.load(id) === 'loaded') {
          data = scoresStore.results ?? undefined
        }
        if (signal.aborted) return
        if (!data || data.session_id !== id) throw new Error('考试已变化')
        // 两次请求之间可能重批或撤销确认，不能展示过期的成绩轮播。
        if (scan && (data.summary.needs_review_item_count || data.summary.ungraded_item_count
          || data.summary.failed_item_count || data.students.some(s => s.status !== 'complete'))) {
          issue.value = prior ? '上次考试的评分状态有变化，请重新读取' : '评分状态有变化，请重新读取本场进度'
          return
        }
        const scores = reportFor(data)
        if (!scores.students.length) {
          issue.value = '还没有可统计的完整成绩'
          return
        }
        report.value = scores
        if (!scan) return
        const result = first?.findings ?? await findings
        if (signal.aborted) return
        if (!result) throw new Error('无法读取讲评')
        causes.value = highlights(result, scores)
        follow.value = result.follow
      } catch {
        if (!signal.aborted) issue.value = prior ? '上次讲评暂时无法读取'
          : report.value ? '本场错因暂时无法读取' : '本场成绩暂时无法读取'
      } finally {
        if (!signal.aborted) loading.value = false
      }
    }
    void read(id, kind === 'scan')
  })

  watch([inputs, finished, report, causes, loading], ([input, done, scores, facts, reading]) => {
    const { overview: home, readiness, analysis, training, jobs } = input
    if (home && done && scores && !reading && !issue.value && (facts || exam.value?.kind === 'zhixue_import')
      && readiness && analysis && training && !jobs.length) {
      store.rememberCompleted(home, { report: scores, causes: facts, readiness, analysis, training })
    }
  })

  const currentReport = computed(() => finished.value ? report.value : undefined)
  const currentCauses = computed(() => finished.value ? causes.value : undefined)
  return { finished, previous, busy, currentReport, currentCauses, causes, follow, pending, pendingIssue,
    loading, issue }
}
