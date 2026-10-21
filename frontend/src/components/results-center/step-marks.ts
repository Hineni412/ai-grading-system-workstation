import type {
  CropLayoutSegment,
  ResolvedReviewItem,
  ReviewRubricPoint,
  ReviewRubricSection,
} from '../../api/review'

export interface StepEvidenceBox {
  page: 'front' | 'back'
  x: number
  y: number
  w: number
  h: number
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
  carriedFrom: number | null
  box: StepEvidenceBox | null
  tone: 'success' | 'danger' | 'warning'
  teacherOverride: boolean
  /** 教师改分时的教师分；无改分时等于 aiScore。 */
  displayScore: number
}

const CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩'
export const circledStep = (n: number) => CIRCLED[n - 1] ?? String(n)

export const stepMarkKey = (step: StepAssessmentLike) =>
  `${String(step.part_id ?? '')}::${String(step.step_id ?? '')}`

export function asStepBox(value: unknown): StepEvidenceBox | null {
  if (value === null || typeof value !== 'object') return null
  const v = value as Record<string, unknown>
  if (v.page !== 'front' && v.page !== 'back') return null
  for (const k of ['x', 'y', 'w', 'h'] as const) {
    if (typeof v[k] !== 'number' || !Number.isFinite(v[k] as number)) return null
  }
  const w = v.w as number
  const h = v.h as number
  if (w <= 0 || h <= 0) return null
  return { page: v.page, x: v.x as number, y: v.y as number, w, h }
}

/** 深度复核草稿步骤分 → 与教师分同构的键值表（键 `${partId}::${stepId}`）。 */
export function draftStepsToScoreMap(
  stepScores: readonly { partId: string; stepId: string; scoreText: string }[] | undefined,
): Record<string, number> | null {
  if (!stepScores?.length) return null
  const out: Record<string, number> = {}
  for (const step of stepScores) {
    const score = Number(String(step.scoreText ?? '').trim())
    if (Number.isFinite(score)) out[`${step.partId || ''}::${step.stepId}`] = score
  }
  return out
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

/** 步骤在卷面上的显示数据：full/equivalent 绿、none 红、uncertain 橙虚线；教师分覆盖。 */
export function buildStepMarks(
  item: ResolvedReviewItem,
  rubric: ReviewRubricSection | null | undefined,
  teacherSteps?: Record<string, number> | null,
): StepMark[] {
  const raw = item.metadata?.step_assessments
  if (!Array.isArray(raw) || !raw.length) return []
  const steps = raw as StepAssessmentLike[]
  const points: ReviewRubricPoint[] = Array.isArray(rubric?.points) ? rubric.points : []
  // 与评分步骤表 ①②③ 同序：命中评分点时取其在 points 中的序号，否则保持 AI 返回顺序。
  const matchPoint = (step: StepAssessmentLike) => {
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
  return steps.map((step, i) => {
    const stepId = String(step.step_id ?? '')
    const partId = String(step.part_id ?? '')
    const point = matchPoint(step)
    const aiScore = Number(step.score_awarded ?? 0) || 0
    const achievement = String(step.achievement ?? 'none')
    const maxScore = point
      ? Number(point.score) || 0
      : achievement === 'full' || achievement === 'equivalent' ? aiScore : 0
    const carriedRef = typeof step.carried_error_from === 'string' ? step.carried_error_from.trim() : ''
    const carriedIdx = carriedRef ? steps.findIndex((s) => String(s.step_id) === carriedRef) : -1
    const carriedFrom = carriedIdx >= 0 ? pointIndex[carriedIdx]! : null
    const teacherScore = teacherScoreFor(teacherSteps, String(point?.part_id || partId), stepId)
    const teacherOverride = teacherScore !== undefined
      && Number.isFinite(teacherScore)
      && teacherScore !== aiScore
    let tone: StepMark['tone'] = 'success'
    if (teacherOverride) tone = teacherScore! >= maxScore ? 'success' : 'danger'
    else if (achievement === 'uncertain') tone = 'warning'
    else if (achievement === 'none' || carriedFrom !== null) tone = 'danger'
    return {
      key: `${String(point?.part_id || partId)}::${stepId}`,
      index: pointIndex[i]!,
      stepId,
      partId: String(point?.part_id || partId),
      goal: String(point?.core_goal ?? ''),
      maxScore,
      aiScore,
      achievement,
      brief: typeof step.brief === 'string' ? step.brief.trim() : '',
      fullText: String(step.missing_or_error || step.reason || ''),
      carriedFrom,
      box: asStepBox(step.evidence_box),
      tone,
      teacherOverride,
      displayScore: teacherOverride ? Number(teacherScore) : aiScore,
    }
  })
}

export function hasStepMarks(item: ResolvedReviewItem | null | undefined): boolean {
  const raw = item?.metadata?.step_assessments
  return Array.isArray(raw) && raw.some(
    (s) => asStepBox((s as StepAssessmentLike | null | undefined)?.evidence_box) !== null,
  )
}

/** 教师已确认的卷面步骤分：revision 对齐才生效（同 PaperWalkthroughCard.steps）。 */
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
  return {
    page: seg.page,
    x: seg.left + ((box.x - seg.x) / seg.w) * seg.width,
    y: seg.top + ((box.y - seg.y) / seg.h) * seg.height,
    w: (box.w / seg.w) * seg.width,
    h: (box.h / seg.h) * seg.height,
  }
}
