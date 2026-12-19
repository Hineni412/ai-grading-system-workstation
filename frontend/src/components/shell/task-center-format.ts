import { TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { reportTypeLabel } from '../file-center/report-format'
import type { RouteLocationRaw } from 'vue-router'
import type { WorkspaceRouteId } from '../../navigation'
import { gradingOutcome } from '../scan-grading/scan-stage'

const names: Record<string, string> = {
  review_lesson_export: '导出课堂讲评 HTML', review_lesson_ai: 'AI 辅助讲评备课',
  personal_report_bundle: '导出学生个人报告',
  ops_backup: '数据备份', ops_restore_prepare: '准备恢复备份',
  ops_transfer_export: '导出迁机数据', ops_transfer_import_prepare: '准备导入迁机数据',
  ops_migration_prepare: '准备升级数据', scan_analysis: '扫描预检',
  grading_run: '答卷批改', grading: '答卷批改',
  config_generation: '试卷分析与入库', config_generate: '生成评分依据', import_diagnosis: '已有考试作答诊断',
  class_analysis_generate: 'AI 整理（错因、班级与个人报告）', class_analysis: '生成班级分析',
  individual_report: '生成学生个人报告', question_bank_sync: '考试试题入库与分析',
  question_import: '试卷导入', tagging_sync: '题目标签与判定点分析',
  criterion_backfill: '补齐题目判定点', question_bank_repair: '补齐题库资料',
  question_generation: '数学 AI 生题',
  classification_organize: '整理分类储备', classification_publish: '确认分类建议',
  chapter_type_organize: '整理章节题型建议',
  question_type_pool: '整理题型储备', question_type_pool_publish: '发布新题型',
  question_entrance_trends: '生成中考趋势报告',
  knowledge_link: '关联知识点与关键步骤', taxonomy_suggestion: '整理知识标准建议',
  assembly_export: '导出组卷', wrong_question_export: '导出错题本',
  personalized_handout_export: '导出训练讲义', answer_draft: '生成答案草稿',
  ai_assembly_spec: '生成组卷要求',
  semester_mastery_update: '更新学期掌握度',
}

export function taskName(job: JobResponse): string {
  if (job.job_type === 'report_export') return `生成${reportTypeLabel(job.payload.report_type)}`
  if (job.job_type.startsWith('workspace_ai.')) return '工作台智能处理'
  return names[job.job_type] ?? '后台处理'
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : 0
}

function items(value: unknown): number { return Array.isArray(value) ? value.length : 0 }

function mapping(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : {}
}

const questionBankSyncSteps = new Map([
  ['questions', '题目记录'], ['tags', '标签'], ['evidence', '解题证据'], ['criteria', '判定点'],
  ['links', '本场题目与题库的关联'], ['snapshot', '本场冻结资料'],
  ['knowledge_points', '细项知识点关联'], ['skills', '关键步骤关联'],
])

export interface TaskOutcome { label: string; tone: 'neutral' | 'success' | 'warning' | 'error'; note: string }

export function questionImportOutcome(job: JobResponse): TaskOutcome {
  if (job.status === 'cancelled') {
    return { label: '已取消', tone: 'neutral', note: '试卷导入已取消，已保存的题目仍可查看。' }
  }
  const result = job.result
  const file = mapping(Array.isArray(result.files) ? result.files[0] : null)
  const status = file.status
  if (result.outcome === 'partial') {
    return { label: '部分完成', tone: 'warning', note: '部分试卷已入库。请在导入记录查看各文件结果。' }
  }
  if (status === 'needs_ocr') {
    return { label: '待文字识别', tone: 'warning', note: '试卷尚未入库。可上传带文字层的 PDF。' }
  }
  if (status === 'no_questions') {
    return { label: '未提取到题目', tone: 'warning', note: '试卷尚未入库。请核对文件中的题干和题号。' }
  }
  if (job.status === 'failed' || result.outcome === 'failed') {
    return { label: '未完成', tone: 'error', note: job.error === 'question import request is unavailable'
      ? '找不到本次上传文件，请重新上传。' : '试卷没有完成入库。' }
  }
  if (status === 'duplicate' || items(result.duplicate_papers) > 0) {
    return { label: '重复已跳过', tone: 'neutral', note: '已匹配题库中的试卷，保留原卷和已有资料。' }
  }
  const note = '题目记录已入库。标签和判定点分析另行处理。'
  if (status === 'needs_review') {
    return { label: '已入库', tone: 'success', note: '试卷已保存，可随时在试卷库打开原卷对照。' }
  }
  if (status === 'imported' || (count(result.imported_papers) > 0
    && items(result.imported_paper_ids) > 0 && count(result.question_count) > 0)) {
    return { label: '已入库', tone: 'success', note }
  }
  return { label: '待核对导入结果', tone: 'warning', note: '这条导入记录没有可确认的入库结果。' }
}

export function taskOutcome(job: JobResponse): TaskOutcome {
  if (job.job_type === 'grading_run' && count(job.result.cancelled_run_id)) {
    return { label: '已取消', tone: 'neutral', note: '本次批改已取消，已保存的成绩仍可查看。' }
  }
  if (job.cancel_requested && !TERMINAL_JOB_STATUSES.has(job.status)) {
    return { label: '正在取消', tone: 'neutral', note: '已请求取消，等待当前处理阶段停止。' }
  }
  const result = job.result
  if (job.job_type === 'question_generation' && job.status === 'succeeded') {
    if (result.status === 'unknown') return { label: '结果未知', tone: 'warning', note: '请在生题记录核实请求结果，暂不重复发送。' }
    if (result.needs_review) return { label: '待处理', tone: 'warning', note: '请到生题白板查看题卡上的提示。' }
    if (result.status === 'failed' || result.status === 'partial') {
      return { label: result.status === 'failed' ? '未完成' : '部分完成', tone: 'warning', note: '请在生题记录中查看原因。' }
    }
    if (Array.isArray(result.model_usage)) {
      const calls = result.model_usage.flatMap(u =>
        u && typeof u.model === 'string' && Number.isInteger(u.calls)
          ? [(u.role === 'general' ? '通用' : '命题') + ' · ' + u.model + ' ' + u.calls + ' 次'] : [])
      if (calls.length) return { label: '已完成', tone: 'success', note: calls.join('，') }
    }
  }
  if (job.job_type === 'question_import' && TERMINAL_JOB_STATUSES.has(job.status)) {
    return questionImportOutcome(job)
  }
  if (job.job_type === 'config_generation' && result.outcome === 'stale' && TERMINAL_JOB_STATUSES.has(job.status)) {
    return { label: '已结束', tone: 'neutral', note: '本场评分依据已变化，原任务停止处理题框。' }
  }
  if (job.job_type === 'question_bank_sync' && TERMINAL_JOB_STATUSES.has(job.status)) {
    if (result.outcome === 'stale') {
      return { label: '任务已失效', tone: 'neutral', note: result.reason === 'intake_already_complete'
        ? '本场试题已完整入库。' : '考试来源或同步任务已变化，请查看当前入库进度。' }
    }
    const steps = Array.isArray(result.missing_steps) ? result.missing_steps : []
    const labels = [...questionBankSyncSteps].filter(([step]) => steps.includes(step)).map(([, label]) => label)
    const missing = labels.length > 0 ? `仍需处理${labels.join('、')}。` : ''
    if (result.outcome === 'partial' || result.outcome === 'failed') {
      const partial = result.outcome === 'partial'
      return { label: partial ? '部分完成' : '未完成', tone: partial ? 'warning' : 'error',
        note: `${partial ? '已保存的资料仍可使用。' : '本次入库未完成。'}${missing}请返回考试配置查看。` }
    }
  }
  if (job.status !== 'succeeded') {
    const label = { queued: '等待中', running: '进行中', paused: '已暂停', failed: '未完成', cancelled: '已取消' }[job.status]
    return { label, tone: job.status === 'failed' ? 'error' : 'neutral', note: '' }
  }
  if (job.job_type === 'grading_run') {
    const summary = { ...mapping(result.summary), ...mapping(result.remaining) }
    return gradingOutcome(String(result.outcome === 'complete' ? 'completed' : result.outcome ?? result.state ?? 'finished'), {
      failed: count(summary.failed), incomplete: count(summary.incomplete),
      conflicts: count(summary.conflicts), pending: count(summary.pending),
      needsReview: count(summary.scan_issues) + count(summary.unmatched) + count(summary.review) > 0,
    })
  }
  const notSent = items(result.not_sent_question_ids)
  const channelNotSent = count(result.channel_paused_count)
    || (result.stop_category === 'channel_paused' ? notSent || items(result.not_sent) : 0)
  if (channelNotSent > 0) return { label: '渠道已暂停', tone: 'warning',
    note: `渠道连续出错，已暂停；${channelNotSent} 道题未发送，可稍后重新分析，不会重复收费。` }
  if (notSent > 0 && ['tagging_sync', 'question_bank_repair'].includes(job.job_type)) {
    const reason = result.stop_category === 'first_batch_rejected' ? '首批分析未通过校验。' : '任务已停止。'
    return { label: result.outcome === 'failed' ? '未完成' : '部分完成', tone: 'warning',
      note: `${reason}${notSent} 道题未发送，可从题库继续补齐。` }
  }
  const pendingClassification = items(result.classification_pending_question_ids)
  if (pendingClassification && ['question_bank_repair', 'knowledge_link'].includes(job.job_type)) {
    const attention = count(result.needs_attention_count)
    return { label: '部分完成', tone: 'warning',
      note: (attention ? `仍有 ${attention} 道题的资料需要处理。` : '')
        + `${pendingClassification} 道题的分类请求需要核对。可在题库任务记录中免费恢复已有返回。` }
  }
  if (job.job_type === 'question_bank_repair'
    && typeof result.needs_attention_count === 'number' && Number.isFinite(result.needs_attention_count)) {
    const attention = Math.max(0, Math.trunc(result.needs_attention_count))
    const awaiting = count(result.awaiting_classification_count)
    if (attention > 0) return { label: '部分完成', tone: 'warning', note: `仍有 ${attention} 道题需要处理。` }
    if (awaiting > 0) return { label: '全部完成', tone: 'success',
      note: `其中 ${awaiting} 道题待归类，已进入分类储备，不需要再次分析。` }
    return { label: '全部完成', tone: 'success', note: '' }
  }
  if (job.job_type === 'knowledge_link') {
    const linkNotSent = items(result.not_sent)
    if (linkNotSent > 0) {
      const stop = String(result.stop_category ?? '')
      const reason = stop === 'authorization_limit'
        ? `已达本次确认的请求次数上限，${linkNotSent} 道题的关联未发送。`
        : ['invalid_request', 'parameter_incompatible', 'authentication'].includes(stop)
          ? `服务拒绝请求，${linkNotSent} 道题的关联未发送。`
          : stop === 'local_storage'
            ? `本地保存失败，${linkNotSent} 道题的关联未发送；已收到的返回可免费接收。`
            : `${linkNotSent} 道题的关联未发送。`
      return { label: '部分完成', tone: 'warning', note: `${reason}请到题库“处理结果”查看。` }
    }
    const linkFailed = count(result.questions_failed)
    if (linkFailed > 0) return { label: '部分完成', tone: 'warning',
      note: `仍有 ${linkFailed} 道题的关联未补上。请到题库“处理结果”查看。` }
  }
  const classificationTask = ['classification_organize', 'chapter_type_organize', 'question_type_pool'].includes(job.job_type)
  if (classificationTask && result.outcome === 'ready_for_review') {
    return { label: '等待教师核对', tone: 'warning', note: '分类建议已保存，请到题库待处理页逐组确认，确认前不会发布新词。' }
  }
  if (classificationTask && result.outcome === 'outcome_unknown') {
    return { label: '未完成', tone: 'warning', note: '本次请求结果未知，请保留原任务，不会自动重发。' }
  }
  if (classificationTask && ['dismissed', 'no_suggestions'].includes(String(result.outcome))) {
    return { label: '继续储备', tone: 'neutral', note: '本批没有发布新词，题目继续积累；已保存的建议仍可复用。' }
  }
  if ((classificationTask || ['classification_publish', 'question_type_pool_publish'].includes(job.job_type)) && result.outcome === 'published') {
    return { label: '已确认', tone: items(result.excluded) ? 'warning' : 'success',
      note: items(result.excluded) ? '所选建议已确认，变化的题目已跳过；其余内容继续储备。' : '所选建议已确认，其余内容继续储备。' }
  }
  if (job.job_type === 'config_generation' && result.scoring_draft_available === true) {
    return { label: '待核对分值', tone: 'warning', note: '评分步骤已就绪，请进入本场赋分核对并保存。' }
  }
  if (job.job_type === 'config_generation' && result.config_saved === true && items(result.classification_pending_source_refs)) {
    return { label: '评分依据已保存', tone: 'success', note: '可在本场分析结果中核对分类记录，不影响批改。' }
  }
  const summary = mapping(result.summary)
  const failed = count(result.failed_count) || count(result.failed) || items(result.failed_question_ids)
    || items(result.failed_students) || count(summary.failed)
  const review = count(result.review_count) || count(result.taxonomy_review_count)
    || count(result.criteria_needs_review_count)
    || items(result.review_question_ids) || items(result.criteria_needs_review_question_ids)
  const partial = result.outcome === 'partial' || result.status === 'partial'
    || failed > 0 || items(result.remaining) > 0 || count(result.failed_batch_count) > 0
    || result.exam_intake_complete === false || result.score_allocation_failed === true
    || result.score_allocation_pending === true
    || ['failed', 'partial', 'pending', 'queued', 'running'].includes(String(result.question_bank_sync_state ?? ''))
  if (result.outcome === 'failed' || result.status === 'failed') {
    return { label: '未完成', tone: 'error', note: '本次处理已结束，但业务结果未完成；请返回原操作页面检查。' }
  }
  if (['class_analysis_generate', 'class_analysis'].includes(job.job_type) && result.status === 'not_configured') {
    return { label: '未完成', tone: 'warning', note: 'AI 整理未运行：请先在 设置 → AI 与数据 绑定通用模型，再到成绩中心点「AI 整理」。' }
  }
  if (partial) {
    const reason = result.exam_intake_complete === false ? '题库入库尚未完成。'
      : result.score_allocation_pending === true || result.score_allocation_failed === true ? '本场赋分尚未完成。'
        : items(result.remaining) > 0 ? `仍有 ${items(result.remaining)} 道题的资料未补齐。`
          : failed > 0 && ['tagging_sync', 'question_bank_sync', 'config_generation', 'criterion_backfill'].includes(job.job_type)
            ? `仍有 ${failed} 道题未完成。` : '仍有未完成项目。'
    return { label: '部分完成', tone: 'warning', note: `${reason}${review > 0 ? '另有结果需要教师核对。' : ''}请返回原操作页面处理。` }
  }
  if (review > 0 || result.needs_teacher_resolution === true
    || (job.job_type === 'scan_analysis' && count(summary.issues) > 0)) {
    return { label: '等待教师核对', tone: 'warning', note: '本次处理已结束，仍有结果需要教师核对；请返回原操作页面查看。' }
  }
  if (result.outcome === 'prepared_restart_required') {
    return { label: '等待重启完成', tone: 'warning', note: '准备工作已完成，请回到数据与空间查看后续步骤。' }
  }
  if (['tagging_sync', 'config_generation', 'question_bank_sync', 'question_bank_repair'].includes(job.job_type)
    && result.outcome !== 'complete') {
    return { label: '处理已结束', tone: 'neutral', note: '任务记录缺少完整业务结果，请返回原操作页面核对。' }
  }
  if ((!names[job.job_type] && job.job_type !== 'report_export') || job.job_type.startsWith('workspace_ai.')) {
    return { label: '处理已结束', tone: 'neutral', note: '请返回原操作页面查看业务结果。' }
  }
  return { label: '全部完成', tone: 'success', note: '' }
}

const detailLabels: Record<string, string> = {
  preparing: '正在准备', starting: '正在启动', processing: '正在处理',
  loading: '正在读取资料', indexing: '正在登记导入结果', importing: '正在导入试卷',
  binding: '正在关联资料', ready_to_publish: '正在检查并保存结果',
  publishing: '正在保存结果', published: '结果已保存', complete: '本次处理已结束',
  completed: '本次处理已结束', finished: '本次处理已结束', partial: '本次处理已结束，仍有未完成项目',
  failed: '本次处理未完成', paused: '处理已暂停', cancelled: '处理已取消',
  restart_required: '准备工作已完成，等待重启', mapping: '正在关联评分依据与题目',
  generating_reports: '正在生成报告', creating_safety_backup: '正在创建操作前备份',
  'Waiting to generate grading configuration.': '正在等待分析试卷与生成评分依据',
  'Generating grading configuration.': '正在分析试卷与生成评分依据',
  'Preparing source questions.': '正在准备试卷题目',
  'Finalizing grading configuration.': '正在完成本场赋分与校验',
  'Grading configuration generated.': '本场评分依据已生成',
}

export function taskDetail(job: JobResponse): string {
  const outcome = taskOutcome(job)
  if (outcome.note) return outcome.note
  const detail = job.detail.trim()
  const graded = /^graded=(\d+) failed=(\d+)$/.exec(detail)
  if (graded) return `已批改 ${graded[1]} 份答卷，失败 ${graded[2]} 份。`
  const batch = /^(?:processing )?batch (\d+)(?:\/| of )(\d+)$/.exec(detail)
  if (batch) return `正在处理第 ${batch[1]} / ${batch[2]} 批。`
  if (detailLabels[detail]) return detailLabels[detail]
  // 保留已有中文业务说明；机器状态、英文异常及文件名使用中文兜底。
  const words = detail.match(/[A-Za-z]+/g) ?? []
  if (/[\u3400-\u9fff]/u.test(detail) && !/[A-Za-z]:[\\/]|https?:|[/\\]|\.(?:zip|docx|pdf|xlsx)\b/i.test(detail)
    && words.every(word => ['AI', 'PDF', 'Word', 'JSON', 'OCR'].includes(word))) return detail
  if (job.status === 'paused') return '任务已暂停，可回到原页面查看。'
  if (job.status === 'failed') return '本次处理未完成，请返回原操作页面检查。'
  if (job.status === 'cancelled') return '本次处理已取消。'
  if (job.status === 'succeeded') return '本次任务已完成。'
  return job.status === 'queued' ? '正在等待处理。' : '正在处理。'
}

export function taskScope(job: JobResponse, examNames: Map<number, string>, paperLabel?: string): string {
  if (job.job_type === 'personal_report_bundle') {
    const ids = Array.isArray(job.payload.session_ids) ? job.payload.session_ids : []
    return `考试：${ids.map(id => examNames.get(Number(id)) ?? `第 ${id} 场考试`).join('、')} · ${String(job.payload.scope_label ?? '所选学生')}`
  }
  const id = job.payload.session_id ?? job.result.session_id
  if (typeof id === 'number' && Number.isSafeInteger(id) && id > 0) {
    return `考试：${examNames.get(id) ?? `第 ${id} 场考试（名称暂不可用）`}`
  }
  if (paperLabel) return paperLabel
  if (job.job_type.startsWith('ops_')) return '系统数据'
  if (job.job_type === 'personalized_handout_export') return `训练讲义 · 推荐草稿 ${job.payload.draft_id ?? '编号未记录'}`
  if (job.job_type === 'assembly_export') return '组卷草稿'
  if (job.job_type === 'wrong_question_export') return '所选学生的本学期错题'
  if (['taxonomy_suggestion', 'knowledge_link', 'criterion_backfill'].includes(job.job_type)) return '题库知识与判定标准'
  if (['classification_organize', 'classification_publish', 'chapter_type_organize', 'question_type_pool', 'question_type_pool_publish'].includes(job.job_type)) return '题库分类储备'
  if (job.job_type.startsWith('workspace_ai.')) return '工作台'
  return '所属对象未记录'
}

export function needsAttention(job: JobResponse): boolean {
  if (job.status === 'paused') return true
  if (!TERMINAL_JOB_STATUSES.has(job.status)) return false
  const { tone } = taskOutcome(job)
  return tone === 'warning' || tone === 'error'
}

export interface TaskTarget {
  route: RouteLocationRaw
  source: WorkspaceRouteId | 'grading-run'
  sessionId: number | null
}

export function taskSessionId(job: JobResponse): number | null {
  const id = job.payload.session_id ?? job.result.session_id
  return typeof id === 'number' && Number.isSafeInteger(id) && id > 0 ? id : null
}

const pageTargets: Record<string, { path: string; source: WorkspaceRouteId }> = {
  question_import: { path: '/question-bank', source: 'question-bank' },
  tagging_sync: { path: '/question-bank', source: 'question-bank' },
  question_bank_repair: { path: '/question-bank', source: 'question-bank' },
  question_generation: { path: '/question-generation', source: 'question-bank' },
  criterion_backfill: { path: '/question-bank', source: 'question-bank' },
  knowledge_link: { path: '/question-bank', source: 'question-bank' },
  answer_draft: { path: '/question-bank', source: 'question-bank' },
  taxonomy_suggestion: { path: '/question-bank', source: 'question-bank' },
  classification_organize: { path: '/question-bank', source: 'question-bank' },
  classification_publish: { path: '/question-bank', source: 'question-bank' },
  chapter_type_organize: { path: '/question-bank', source: 'question-bank' },
  question_type_pool: { path: '/question-bank', source: 'question-bank' },
  question_type_pool_publish: { path: '/question-bank', source: 'question-bank' },
  assembly_export: { path: '/question-assembly', source: 'question-assembly' },
  ai_assembly_spec: { path: '/question-assembly', source: 'question-assembly' },
  personalized_handout_export: { path: '/training', source: 'training' },
}

export function taskTarget(job: JobResponse, paperId?: number): TaskTarget | null {
  const sessionId = taskSessionId(job)
  if (job.job_type === 'wrong_question_export') {
    return { route: { path: '/training', query: { wrong_book_job: job.id } }, source: 'training', sessionId: null }
  }
  if (['review_lesson_export', 'review_lesson_ai'].includes(job.job_type)) {
    return sessionId === null ? null : { route: { path: '/results', query: { session: sessionId, tab: 'lesson',
      class: String(job.payload.class_name ?? '') } }, source: 'results', sessionId: null }
  }
  if (['config_generation', 'config_generate', 'question_bank_sync'].includes(job.job_type)) {
    return sessionId === null ? null : { route: '/sessions', source: 'sessions', sessionId }
  }
  if (['scan_analysis', 'grading_run', 'grading'].includes(job.job_type)) {
    return sessionId === null ? null : {
      route: job.job_type !== 'grading_run' && taskOutcome(job).label === '等待教师核对'
        ? '/grading' : `/sessions/${sessionId}/grading-run`,
      source: 'grading-run', sessionId,
    }
  }
  if (['class_analysis_generate', 'class_analysis', 'individual_report', 'report_export'].includes(job.job_type)) {
    return sessionId === null ? null : {
      route: { path: '/results', query: { session: sessionId } }, source: 'results', sessionId: null,
    }
  }
  if (job.job_type === 'personal_report_bundle') {
    return { route: { path: '/results', query: { tab: 'exports' } }, source: 'results', sessionId: null }
  }
  if (job.job_type.startsWith('ops_')) {
    return { route: { path: '/settings', query: { section: 'ai' } }, source: 'settings', sessionId: null }
  }
  const target = pageTargets[job.job_type]
  if (job.job_type === 'question_entrance_trends') {
    return { route: { path: '/question-bank', query: { tab: 'entrance' } }, source: 'question-bank', sessionId: null }
  }
  if (['classification_organize', 'classification_publish', 'chapter_type_organize', 'question_type_pool', 'question_type_pool_publish'].includes(job.job_type)) {
    return { route: { path: '/question-bank', query: { tab: 'todo' } }, source: 'question-bank', sessionId: null }
  }
  if (['question_bank_repair', 'knowledge_link'].includes(job.job_type)) {
    return { route: { path: '/question-bank', query: { tab: 'todo' } }, source: 'question-bank', sessionId: null }
  }
  if (!target) return null
  return {
    route: { path: target.path, query: target.source === 'question-bank' && paperId ? { paper: paperId } : {} },
    source: target.source, sessionId: null,
  }
}
