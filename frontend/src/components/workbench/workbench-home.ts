import type { RecentSessionSummary, WorkbenchOverview, WorkbenchProgress } from '../../api/workbench'
import type { RegionReadiness } from '../../api/template-regions'
import type { SessionQuestionBankAnalysisStatus } from '../../api/session-question-bank-sync'
import type { TrainingPaperListResponse } from '../../api/training'
import { PAPER_STAGES, paperWorkItem } from '../../features/training/training-papers'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import type { StepProgressStep } from '../design-system/StepProgress.vue'
import type { ResourceState } from '../../stores/workbench'
import type { StatusTone } from '../design-system/StatusBadge.vue'
import { gradingRunState, type ScanStageId } from '../scan-grading/scan-stage'

export interface HomeInputs {
  sessionId: number | null
  overview: WorkbenchOverview | null
  readiness: RegionReadiness | null
  analysis: SessionQuestionBankAnalysisStatus | null
  jobs: JobResponse[]
  training?: TrainingPaperListResponse | null
}
export interface TodoRow {
  id: string; module: string; tone: StatusTone; title: string; fact: string; action: string; path: string
  group?: 'exam' | 'training'
  progress?: { now: number; total: number; label: string }
}
export function setupHint(readiness: RegionReadiness): string {
  return [!readiness.scoring_configured && '评分依据未完成', !readiness.template_ready && '样卷题框未确认']
    .filter(Boolean).join('，') || '已完成'
}
export function setupPath(sessionId: number, readiness: RegionReadiness | null): string {
  return readiness?.scoring_configured ? `/sessions/${sessionId}/regions` : '/sessions'
}
export function activeJobs(jobs: JobResponse[]): JobResponse[] {
  return jobs.filter(job => !TERMINAL_JOB_STATUSES.has(job.status))
}
export function gradingAllowsCompletion(state: string | null | undefined): boolean {
  return !state || ['completed', 'finished', 'review_required'].includes(state)
}

function incompleteScoringFact(progress: WorkbenchProgress, state: string | null | undefined): string {
  if (progress.incomplete_papers) return `${progress.incomplete_papers} 份答卷待补评分`
  if (state === 'partial' && !progress.failed_papers) return '上次批改有评分未完成'
  return ''
}

export function recentExamActions({ session, progress, review }: RecentSessionSummary) {
  if (session.kind !== 'scan') return []
  const state = session.grading_state ?? session.status
  const preflightFacts = [
    progress.unmatched_papers > 0 && `${progress.unmatched_papers} 份未匹配`,
    progress.scan_issue_students > 0 && `${progress.scan_issue_students} 人扫描异常`,
  ].filter(Boolean).join(' · ')
  const gradingActive = state === 'grading' || gradingRunState(state).active
  const pendingPapers = progress.matched_papers - progress.graded_papers - progress.failed_papers
  const gradingFacts = [
    progress.failed_papers > 0 && `${progress.failed_papers} 份批改失败`,
    pendingPapers > 0 && !gradingActive && `${pendingPapers} 份待批改`,
  ].filter(Boolean).join(' · ')
  const incomplete = incompleteScoringFact(progress, state)
  const reviewFacts = [incomplete, review.item_count > 0 && `${review.item_count} 项待复核`]
    .filter(Boolean).join(' · ')
  const actions: { stage: ScanStageId; fact: string; label: string }[] = [
    { stage: 'prepare', fact: preflightFacts, label: '核对预检' },
    { stage: 'grade', fact: gradingFacts, label: '去批改' },
    { stage: 'review', fact: reviewFacts, label: incomplete ? '查看缺项' : '去复核' },
  ]
  return actions.filter(action => action.fact)
}

export function buildTodoRows({ sessionId, overview, readiness, analysis, jobs, training }: HomeInputs) {
  const need: TodoRow[] = [], suggestions: TodoRow[] = []
  let reports: TodoRow | null = null
  const row = (id: string, title: string, fact: string, action: string, path: string,
    module = '考试', tone: StatusTone = 'info'): TodoRow => ({ id, title, fact, action, path, module, tone })
  const trainingRows: TodoRow[] = []
  const waitingRows: TodoRow[] = []
  for (const paper of training?.items ?? []) {
    if (paper.group !== 'needs_you' && paper.group !== 'waiting') continue
    const info = PAPER_STAGES[paper.stage]
    const item = paperWorkItem(paper)
    const focus = info.focus ? `&focus=${info.focus}` : ''
    const path = `/training?mode=paper&draft=${encodeURIComponent(paper.draft_id)}&from=workbench${focus}`
    const target = paper.group === 'waiting' ? waitingRows : trainingRows
    target.push({ id: `paper-${paper.draft_id}`, module: info.label, tone: info.tone,
      title: item.title, fact: item.fact, action: item.action, path,
      group: 'training', progress: item.progress })
  }
  const STAGE_ORDER = ['to_review', 'scan_issue', 'to_judge', 'to_publish', 'print_failed', 'to_export', 'to_print', 'draft']
  trainingRows.sort((a, b) =>
    STAGE_ORDER.indexOf((training?.items ?? []).find(p => `paper-${p.draft_id}` === a.id)?.stage ?? 'draft')
    - STAGE_ORDER.indexOf((training?.items ?? []).find(p => `paper-${p.draft_id}` === b.id)?.stage ?? 'draft'))
  const overflow = Math.max(0, trainingRows.length - 4)
  if (sessionId === null || overview?.current_session?.id !== sessionId) {
    return { need: trainingRows.slice(0, 4), waiting: waitingRows, overflow, suggestions, reports }
  }
  const p = overview.progress, r = overview.review, a = overview.anomalies
  const isImport = overview.current_session.kind === 'zhixue_import'
  const gradingPath = `/sessions/${sessionId}/grading-run`
  const setupComplete = !!readiness && (isImport
    ? readiness.scoring_configured
    : readiness.scoring_configured && readiness.template_ready)
  if (readiness && !setupComplete) {
    need.push(row('setup', '完成考试配置',
      isImport ? (readiness.scoring_configured ? '已完成' : '评分依据未完成') : setupHint(readiness),
      '继续配置', setupPath(sessionId, readiness)))
  } else if (isImport && readiness && !(p && p.matched_papers > 0)) {
    need.push(row('import', '导入成绩', '评分依据已就绪，等待上传智学网成绩表', '去导入', `/sessions/${sessionId}/import`))
  } else if (!isImport && readiness && p?.total_papers === 0) {
    need.push(row('upload', '上传答卷', '评分依据与样卷题框已就绪', '上传答卷', gradingPath))
  }
  if (!isImport && a && (a.unmatched_papers > 0 || a.scan_issue_students > 0 || a.failed_papers > 0)) {
    const preflightIssues = [a.unmatched_papers && `${a.unmatched_papers} 份答卷未匹配学生`,
      a.scan_issue_students && `${a.scan_issue_students} 名学生扫描页有问题`].filter(Boolean).join('，')
    const fact = [
      preflightIssues && `${preflightIssues}，请在「答卷与预检」核对`,
      a.failed_papers && `${a.failed_papers} 份批改失败，请在「批改」查看`,
    ].filter(Boolean).join('。')
    need.push(row('anomalies', '处理答卷异常', fact, '去考试批改',
      `${gradingPath}?stage=${preflightIssues ? 'prepare' : 'grade'}`))
  }
  const gradingActive = activeJobs(jobs).some(job => ['grading_run', 'grading'].includes(job.job_type)
    && Number(job.payload.session_id ?? job.result.session_id) === sessionId)
  const runState = overview.current_session.grading_state
  const incomplete = !isImport && p ? incompleteScoringFact(p, runState) : ''
  if (incomplete) {
    need.push(row('incomplete', '处理未完成评分', incomplete, '查看待处理评分', `${gradingPath}?stage=review`))
  }
  const resumable = runState === 'paused' || runState === 'interrupted'
  if (!isImport && p && !gradingActive && (resumable
    || (!runState && p.matched_papers > 0 && p.graded_papers + p.failed_papers < p.matched_papers))) {
    need.push(row('grade', '继续批改', `已批改 ${p.graded_papers}/${p.matched_papers} 份`, '继续批改', `${gradingPath}?stage=grade`))
  }
  if (!isImport && r && r.item_count > 0) {
    need.push(row('review', `复核 ${r.item_count} 项评分`, `涉及 ${r.question_count} 道题`, '开始复核', '/grading'))
  }
  if (analysis?.incomplete_question_ids.length) {
    need.push(row('bank', `补齐本场 ${analysis.incomplete_question_ids.length} 道题的题库资料`,
      '难度、标签、解题证据或判定点未完成', '去补齐', '/question-bank?tab=todo', '题库', 'ai'))
  }
  need.forEach(entry => { entry.group = 'exam' })
  need.push(...trainingRows.slice(0, 4))
  const personalReports = overview.personal_reports
  if (!isImport && personalReports && personalReports.stale > 0) {
    reports = row('reports', `个人报告：${personalReports.stale} 人需重新生成`,
      `${personalReports.current} 人已是最新`, '去查看', '/results?tab=details')
  }
  if (p && gradingAllowsCompletion(runState) && p.matched_papers > 0
    && p.graded_papers + p.failed_papers === p.matched_papers && r?.item_count === 0) {
    suggestions.push(row('assembly', '按失分题组讲义', '班级组卷默认依据最近两场考试，列出得分率低于 70% 的题',
      '去组卷', '/question-assembly?mode=assistant', '组卷', 'ai'))
  }
  return { need, waiting: waitingRows, overflow, suggestions, reports }
}

export type TodoReadIssue = { source: 'overview' | 'readiness' | 'analysis' | 'training'; message: string }

export function overviewReadIssue(state: ResourceState, label: string): string {
  if (state === 'error') return `${label}暂时无法读取`
  if (state === 'stale-error') return `${label}更新失败，显示上次结果`
  return ''
}

export function buildExamSteps({ sessionId, overview, readiness }: HomeInputs): StepProgressStep[] {
  const p = overview?.progress, r = overview?.review
  const exam = overview?.current_session
  const available = sessionId !== null && exam?.id === sessionId
  const isImport = exam?.kind === 'zhixue_import'
  const hasMatchedPapers = (p?.matched_papers ?? 0) > 0
  const hasResults = exam?.has_results ?? (isImport ? hasMatchedPapers : (p?.graded_papers ?? 0) > 0)
  const setupDone = !!readiness && (isImport
    ? readiness.scoring_configured
    : readiness.scoring_configured && readiness.template_ready)
  if (isImport) {
    return [
      { id: 'setup', label: '考试配置', status: setupDone ? 'done' : readiness ? 'in_progress' : 'todo',
        hint: readiness ? (setupDone ? '已完成' : '评分依据未完成') : '状态未读取' },
      { id: 'import', label: '导入成绩', status: hasMatchedPapers ? 'done' : 'todo',
        hint: hasMatchedPapers ? `${p!.matched_papers} 名学生已导入` : setupDone ? '待导入' : '完成配置后导入' },
      { id: 'results', label: '成绩与讲评', status: hasResults ? 'done' : 'todo',
        hint: hasResults ? '可查看' : '导入后可查看' },
    ].map(step => ({ ...step, status: step.status as StepProgressStep['status'], available }))
  }
  const prepareDone = hasMatchedPapers && p?.scan_issue_students === 0 && p.unmatched_papers === 0
  const runState = exam?.grading_state
  const runCanBeComplete = gradingAllowsCompletion(runState)
  const gradeDone = runCanBeComplete && hasMatchedPapers && p?.graded_papers === p?.matched_papers
  const gradeStarted = Boolean(runState && runState !== 'created')
    || (p !== null && p !== undefined && p.graded_papers + p.failed_papers + p.grading_papers > 0)
  const reviewDone = gradeDone && r?.item_count === 0
  let gradeHint = '状态未读取'
  if (gradeDone) gradeHint = gradingRunState('completed').label
  else if (runState === 'partial' && p) gradeHint = incompleteScoringFact(p, runState) || `${p.failed_papers} 份答卷批改失败`
  else if (runState && !runCanBeComplete) gradeHint = gradingRunState(runState).label
  else if (p) {
    if (!hasMatchedPapers) gradeHint = '等待预检'
    else if (!gradeStarted) gradeHint = '待批改'
    else gradeHint = `${p.graded_papers}/${p.matched_papers} 份已批改${p.failed_papers ? ` · 失败 ${p.failed_papers} 份` : ''}`
  }
  return [
    { id: 'setup', label: '考试配置', status: setupDone ? 'done' : readiness ? 'in_progress' : 'todo',
      hint: readiness ? setupHint(readiness) : '状态未读取' },
    { id: 'prepare', label: '答卷与预检', status: prepareDone ? 'done' : p && p.total_papers > 0 ? 'in_progress' : 'todo',
      hint: !p ? '状态未读取' : !p.total_papers ? '待上传' : hasMatchedPapers ? `${p.matched_papers} 份已匹配` : '待匹配' },
    { id: 'grade', label: '批改', status: gradeDone ? 'done' : gradeStarted ? 'in_progress' : 'todo', hint: gradeHint },
    { id: 'review', label: '复核', status: reviewDone ? 'done' : r && r.item_count > 0 ? 'in_progress' : 'todo',
      hint: !r ? '状态未读取' : r.item_count > 0 ? `${r.item_count} 项待复核` : reviewDone || hasResults ? '暂无待复核' : '等待批改' },
    { id: 'results', label: '成绩与讲评', status: hasResults ? 'done' : 'todo',
      hint: hasResults ? '可查看' : '待出分' },
  ].map(step => ({ ...step, status: step.status as StepProgressStep['status'], available }))
}
