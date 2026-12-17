import type {
  CropLayoutSegment,
  ResolvedReviewItem,
  ReviewRubricPoint,
  ReviewRubricSection,
} from '../../api/review'
import { isFiniteNumber, isRecord } from '../../api/validation'
import { displayStepEvidence, stepExplanation, translateGradingReason } from '../../utils/grading-reasons'
import { formatScore } from '../../lib/format'

export interface StepEvidenceBox {
  page: 'front' | 'back'
  x: number
  y: number
  w: number
  h: number
}

export interface AnswerMark {
  kind: 'ink' | 'area' | 'question'
  box: StepEvidenceBox
  label: string
  tone: 'neutral' | 'blank' | StepMark['tone']
  detail?: string
  prefix?: string
}

interface StepAssessmentLike {
  part_id?: string | null
  step_id?: string | null
  achievement?: string | null
  score_awarded?: number | null
  missing_or_error?: string | null
  reason?: string | null
  carried_error_from?: string | null
  brief?: string | null
  evidence_box?: unknown
}

export interface StepMark {
  key: string
  index: number
  stepId: string
  partId: string
  goal: string
  maxScore: number
  aiScore: number
  achievement: string
  brief: string
  fullText: string
  labelPrefix?: string
  carriedFrom: number | null
  box: StepEvidenceBox | null
  tone: 'success' | 'danger' | 'warning'
  teacherOverride: boolean
  /** 教师改分时的教师分；无改分时等于 aiScore。 */
  displayScore: number
}

const CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
export const circledStep = (n: number) => CIRCLED[n - 1] ?? String(n)

export function stepLabel(mark: StepMark): string {
  return (mark.labelPrefix ?? '') + circledStep(mark.index)
}

export function stepNote(mark: StepMark): string {
  const note = mark.fullText || mark.brief
  if (mark.carriedFrom !== null) {
    return [`沿用${circledStep(mark.carriedFrom)}的错误`, note].filter(Boolean).join('，')
  }
  return note || (mark.goal ? `核对「${mark.goal}」` : '未记录具体原因')
}

export function stepCaption(mark: StepMark): string {
  const number = stepLabel(mark)
  if (mark.tone === 'success') return `${number} ${formatScore(mark.displayScore)} 分`
  const note = mark.brief || stepNote(mark)
  return `${number} ${mark.tone === 'warning' ? '待核 · ' : ''}${note}`
}

// 识别不到位置、只剩划掉的笔迹或仅仅是零分，都不能推断为空题。
export function isBlankAnswer(item: ResolvedReviewItem): boolean {
  const { answer_state, answer_regions, answer_evidence_box, step_assessments } = item.metadata
  return answer_state === 'blank' && !item.score_awarded && !asStepBox(answer_evidence_box)
    && !(Array.isArray(answer_regions) && answer_regions.some(r => isRecord(r) && r.kind === 'work'))
    && !(Array.isArray(step_assessments) && step_assessments.some(s => isRecord(s) && asStepBox(s.evidence_box)))
}

export function blankCaption(item: ResolvedReviewItem, prefix = '本题'): string {
  if (!isBlankAnswer(item)) return ''
  return `${prefix}未作答　${formatScore(item.score_awarded)} / ${formatScore(item.max_score)} 分`
}

/** 去掉与逐步说明重复的整题评语，保留书写扣分等额外信息。 */
export function extraExplanation(value: string | null, marks: StepMark[]): string {
  const text = stepExplanation(value)
  if (!text || text === '无扣分说明' || text === '高置信 AI 结果') return ''
  const notes = marks.map(stepNote)
  if (notes.includes(text) || text === notes.join('；')) return ''
  return text.split('；').filter(part => !notes.includes(part.trim())).join('；')
}

export function reviewAnswerText(item: ResolvedReviewItem | null | undefined): string {
  for (const answer of [item?.metadata.recognized_answer, item?.metadata.observed_answer]) {
    if (typeof answer === 'string' && answer.trim()) return answer.trim()
  }
  return ''
}

const OBJECTIVE_TYPES = new Set(['choice', 'fill_blank', 'judgement', 'true_false', 'direct_answer'])

function isObjectiveAnswer(item: ResolvedReviewItem, rubric?: ReviewRubricSection | null): boolean {
  return rubric?.question_type ? OBJECTIVE_TYPES.has(rubric.question_type)
    : typeof item.metadata.answer_state === 'string' && !hasStepMarks(item)
}

export function hasAnswerLocation(item: ResolvedReviewItem): boolean {
  const regions = item.metadata.answer_regions
  return asStepBox(item.metadata.answer_evidence_box) !== null
    || (Array.isArray(regions) && regions.some(region => isRecord(region) && asStepBox(region.box)))
}

export function answerMarksFor(
  item: ResolvedReviewItem,
  rubric: ReviewRubricSection | null | undefined,
  layout: CropLayoutSegment[] | null,
  view: StepEvidenceBox['page'] | 'crop',
): AnswerMark[] {
  const ink = asStepBox(item.metadata.answer_evidence_box)
  const objective = isObjectiveAnswer(item, rubric)
  const blank = isBlankAnswer(item)
  let tone: AnswerMark['tone'] = 'neutral'
  if (blank) tone = 'blank'
  else if (objective && item.score_status === 'ai_review') tone = 'warning'
  else if (objective && item.score_awarded !== null && item.max_score > 0) {
    tone = item.score_awarded >= item.max_score ? 'success' : 'danger'
  }
  const mapBox = (box: StepEvidenceBox) => view === 'crop'
    ? pageBoxToCropRect(box, layout ?? []) : box.page === view ? box : null
  const answer = reviewAnswerText(item)
  const detail = translateGradingReason(
    item.deduction_reason || item.error_summary || displayStepEvidence(item.metadata.review_reason),
    answer ? `作答 ${answer}` : tone === 'warning' ? '请核对作答' : '未记录具体原因',
  )
  const caption = tone === 'blank' ? '未作答'
    : tone === 'success' ? `${formatScore(item.score_awarded)} 分`
      : tone === 'warning' ? `待核 · ${detail}` : detail
  const marks: AnswerMark[] = []
  const inkBox = ink && mapBox(ink)
  if (inkBox) {
    const evidence = (objective ? answer : displayStepEvidence(item.metadata.answer_evidence)) || answer
    const label = evidence ? `作答 ${evidence}` : '作答笔迹'
    marks.push({ kind: 'ink', box: inkBox, label: objective ? caption : label, tone, detail })
  }
  const regions = item.metadata.answer_regions
  if (Array.isArray(regions) && regions.length) {
    for (const region of regions) {
      if (!isRecord(region)) continue
      const stored = asStepBox(region.box)
      const box = stored && mapBox(stored)
      if (!box) continue
      if (region.kind === 'work' && !(inkBox && sameEvidenceBox(inkBox, box))) {
        marks.push({ kind: 'ink', box, label: objective ? caption : '本题作答', tone, detail })
      }
      if (region.kind === 'slot') marks.push({ kind: 'area', box, label: caption, tone, detail })
      if (region.kind === 'question') marks.push({ kind: 'question', box, label: '题目位置', tone: 'neutral' })
    }
  }
  // 整题裁图可能包含题干和其他小问，不能把它当成学生笔迹或空答位。
  return marks
}

export const sameEvidenceBox = (first: StepEvidenceBox, second: StepEvidenceBox) =>
  first.page === second.page && first.x === second.x && first.y === second.y
  && first.w === second.w && first.h === second.h

export const stepMarkKey = (step: StepAssessmentLike) =>
  `${String(step.part_id ?? '')}::${String(step.step_id ?? '')}`

export function asStepBox(value: unknown): StepEvidenceBox | null {
  if (!isRecord(value)) return null
  const { page, x, y, w, h } = value
  if (page !== 'front' && page !== 'back') return null
  if (!isFiniteNumber(x) || !isFiniteNumber(y) || !isFiniteNumber(w) || !isFiniteNumber(h)) return null
  if (w <= 0 || h <= 0) return null
  return { page, x, y, w, h }
}

/** part_id 只在两边都有时才比较（AI 步常不带 part_id，教师/草稿步带）。 */
function teacherScoreFor(
  teacherSteps: Record<string, number> | null | undefined,
  partId: string,
  stepId: string,
): number | undefined {
  if (!teacherSteps) return undefined
  for (const [key, value] of Object.entries(teacherSteps)) {
    const sep = key.indexOf('::')
    const keyPart = sep >= 0 ? key.slice(0, sep) : ''
    const keyStep = sep >= 0 ? key.slice(sep + 2) : key
    if (keyStep !== stepId) continue
    if (keyPart && partId && keyPart !== partId) continue
    return value
  }
  return undefined
}

/** 按评分点顺序生成批注，只有已保存且版本匹配的教师结果能替代原批改。 */
export function buildStepMarks(
  item: ResolvedReviewItem,
  rubric: ReviewRubricSection | null | undefined,
  teacherSteps?: Record<string, number> | null,
): StepMark[] {
  const raw = item.metadata?.step_assessments
  if (!Array.isArray(raw) || isBlankAnswer(item)) return []
  const steps = raw.filter(isRecord).filter(step => String(step.step_id ?? '').trim())
  const saved = item.metadata.teacher_review
  const confirmed = item.teacher_locked && isRecord(saved) && saved.revision === item.revision
    && Array.isArray(saved.steps) ? saved.steps.filter(isRecord) : []
  if (item.teacher_locked && !confirmed.length && (
    (item.score_awarded === item.max_score && steps.some(s => s.achievement !== 'full' && s.achievement !== 'equivalent'))
    || (typeof item.metadata.ai_score_awarded === 'number' && item.metadata.ai_score_awarded !== item.score_awarded))) return []
  const points: ReviewRubricPoint[] = Array.isArray(rubric?.points) ? rubric.points : []
  // 与评分步骤表 ①②③ 同序：命中评分点时取其在 points 中的序号，否则保持 AI 返回顺序。
  const matchPoint = (step: Record<string, unknown>) => {
    const partId = String(step.part_id ?? '')
    const stepId = String(step.step_id ?? '')
    return points.find(
      (p) => p.step_id === stepId && (!partId || !p.part_id || p.part_id === partId),
    )
  }
  const pointIndex = steps.map((step, i) => {
    const point = matchPoint(step)
    return point ? points.indexOf(point) + 1 : i + 1
  })
  const marks = steps.map((step, i): StepMark => {
    const stepId = String(step.step_id ?? '')
    const partId = String(step.part_id ?? '')
    const point = matchPoint(step)
    const aiScore = Number(step.score_awarded ?? 0) || 0
    const achievement = String(step.achievement ?? 'none')
    const maxScore = point
      ? Number(point.score) || 0
      : achievement === 'full' || achievement === 'equivalent' ? aiScore : 0
    const part = point?.part_id || partId
    const record = confirmed.find(s => s.step_id === stepId && (!part || !s.part_id || s.part_id === part))
    const carriedRef = String((record ?? step).carried_error_from ?? '').trim()
    const carriedIdx = carriedRef ? steps.findIndex(s => s.step_id === carriedRef
      && (!part || !s.part_id || s.part_id === part)) : -1
    const carriedFrom = carriedIdx >= 0 ? pointIndex[carriedIdx]! : null
    const teacherScore = teacherScoreFor(teacherSteps, String(point?.part_id || partId), stepId)
    const teacherOverride = teacherScore !== undefined
      && Number.isFinite(teacherScore)
      && teacherScore !== aiScore
    let tone: StepMark['tone'] = 'warning'
    if (teacherScore !== undefined && (teacherOverride || record)) {
      const cap = Number(record?.max_score) || maxScore
      tone = cap > 0 && teacherScore >= cap ? 'success' : 'danger'
    } else if (achievement === 'uncertain') tone = 'warning'
    else if (achievement === 'none' || achievement === 'partial' || carriedFrom !== null) tone = 'danger'
    else if ((achievement === 'full' || achievement === 'equivalent') && aiScore > 0 && aiScore >= maxScore) tone = 'success'
    const evidence = displayStepEvidence(step.student_evidence)
    const teacherOnly = record?.deduction_source === 'teacher'
      || (teacherOverride && aiScore >= (Number(record?.max_score) || maxScore) && tone === 'danger')
    const brief = teacherOnly ? '' : stepExplanation(step.brief)
    const detail = teacherOnly ? displayStepEvidence(record?.teacher_note) || '人工复核扣分'
      : stepExplanation(record?.missing_or_error, step.missing_or_error, record?.reason, step.reason, brief)
    return {
      key: `${String(point?.part_id || partId)}::${stepId}`,
      index: pointIndex[i]!,
      stepId,
      partId: String(point?.part_id || partId),
      goal: String(point?.core_goal ?? ''),
      maxScore: Number(record?.max_score) || maxScore,
      aiScore,
      achievement,
      brief,
      fullText: detail || (evidence ? `作答 ${evidence}` : ''),
      carriedFrom,
      box: asStepBox(step.evidence_box),
      tone,
      teacherOverride,
      displayScore: teacherOverride ? Number(teacherScore) : aiScore,
    }
  })
  // 一题只有一处笔迹框时，可以在该框旁显示简短的整题作答。
  const positioned = marks.filter(mark => mark.box)
  const [mark] = positioned
  if (positioned.length === 1 && mark && mark.tone !== 'success' && !mark.brief && !mark.fullText) {
    const answer = reviewAnswerText(item)
    if (answer && answer.length <= 24 && !/[\r\n。；;？！?!]/u.test(answer)) mark.fullText = `作答 ${answer}`
  }
  return marks
}

export function hasStepMarks(item: ResolvedReviewItem | null | undefined): boolean {
  const raw = item?.metadata?.step_assessments
  return Array.isArray(raw) && raw.some(
    (step) => isRecord(step) && asStepBox(step.evidence_box) !== null,
  )
}

/** 教师已确认的卷面步骤分：revision 对齐才生效。 */
export function teacherStepsFor(item: ResolvedReviewItem): Record<string, number> | null {
  if (!item.teacher_locked) return null
  const review = item.metadata?.teacher_review
  if (review === null || typeof review !== 'object' || Array.isArray(review)) return null
  const rec = review as Record<string, unknown>
  if (Number(rec.revision) !== item.revision) return null
  const steps = rec.steps
  if (!Array.isArray(steps)) return null
  const out: Record<string, number> = {}
  for (const step of steps) {
    if (step === null || typeof step !== 'object') continue
    const s = step as Record<string, unknown>
    const score = Number(s.score_awarded)
    if (!Number.isFinite(score)) continue
    out[`${String(s.part_id ?? '')}::${String(s.step_id ?? '')}`] = score
  }
  return out
}

/** 页面比例框 → 裁剪图坐标：按框中心找到包含段，再映射段内相对位置。 */
export function pageBoxToCropRect(
  box: StepEvidenceBox,
  layout: CropLayoutSegment[],
): StepEvidenceBox | null {
  const seg = layout.find((s) => {
    if (s.page !== box.page) return false
    const cx = box.x + box.w / 2
    const cy = box.y + box.h / 2
    return cx >= s.x && cx <= s.x + s.w && cy >= s.y && cy <= s.y + s.h
  })
  if (!seg || seg.w <= 0 || seg.h <= 0) return null
  const left = Math.max(box.x, seg.x)
  const top = Math.max(box.y, seg.y)
  const right = Math.min(box.x + box.w, seg.x + seg.w)
  const bottom = Math.min(box.y + box.h, seg.y + seg.h)
  return {
    page: seg.page,
    x: seg.left + ((left - seg.x) / seg.w) * seg.width,
    y: seg.top + ((top - seg.y) / seg.h) * seg.height,
    w: ((right - left) / seg.w) * seg.width,
    h: ((bottom - top) / seg.h) * seg.height,
  }
}
