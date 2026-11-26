import {
  fetchReviewItems,
  fetchReviewRubric,
  resolveReviewItem,
  type ResolvedReviewItem,
  type ReviewRubricSection,
} from '../../api/review'
import type {
  ResultsCenterItem,
  ResultsCenterResponse,
  ResultsCenterStudent,
  ResultsScoreStatus,
} from '../../api/results-center'
import {
  fetchRegionWorkspace,
  type Region,
  type RegionWorkspace,
} from '../../api/template-regions'
import { medianOf, resolvedItemScore, studentRate, subQuestionOf } from './results-overview'
import type { ImportCardPage } from '../../api/score-import'

export type PaperMarkState = 'full' | 'partial' | 'zero' | 'pending'

export interface PaperMark {
  key: string
  questionId: string
  page: 'front' | 'back'
  left: number
  top: number
  width: number
  height: number
  score: number | null
  maxScore: number
  state: PaperMarkState
  needsReview: boolean
  items: ResultsCenterItem[]
}

export function paperMarks(
  regions: readonly Region[],
  pages: Readonly<Record<'front' | 'back', { width: number; height: number }>>,
  items: readonly ResultsCenterItem[],
): PaperMark[] {
  const marks: PaperMark[] = []
  for (const region of regions) {
    const questionId = region.mapped_question_id
    if (!questionId) continue
    const page = pages[region.page]
    if (!page || page.width <= 0 || page.height <= 0) continue
    let covered = items.filter((item) => item.question_id === questionId)
    if (!covered.length) {
      covered = items.filter(
        (item) => subQuestionOf(item.question_id)?.parentId === questionId,
      )
    }
    if (!covered.length) continue
    const pending = covered.some((item) => resolvedItemScore(item) === null)
    const score = pending
      ? null
      : covered.reduce(
        (total, item) => total + (resolvedItemScore(item) ?? 0),
        0,
      )
    const maxScore = covered.reduce(
      (total, item) => total + item.max_score,
      0,
    )
    marks.push({
      key: region.region_uuid,
      questionId,
      page: region.page,
      left: (region.x / page.width) * 100,
      top: (region.y / page.height) * 100,
      width: (region.w / page.width) * 100,
      height: (region.h / page.height) * 100,
      score,
      maxScore,
      state: pending
        ? 'pending'
        : score === maxScore ? 'full' : score === 0 ? 'zero' : 'partial',
      needsReview: covered.some(
        (item) => item.needs_review || item.score_status === 'ai_review',
      ),
      items: covered,
    })
  }
  return marks
}

export function itemMarkState(item: ResultsCenterItem): PaperMarkState {
  const score = resolvedItemScore(item)
  if (score === null) return 'pending'
  if (score >= item.max_score) return 'full'
  return score === 0 ? 'zero' : 'partial'
}

export function importedPaperMarks(
  cards: readonly ImportCardPage[],
  items: readonly ResultsCenterItem[],
): PaperMark[] {
  return cards.flatMap((card) => {
    const role = card.card_side
    if (!role || cards.filter((other) => other.card_side === role).length !== 1) return []
    const regions: Region[] = card.regions.map((region, index) => ({
      ...region,
      region_uuid: `import-${card.id}-${index}`,
      page: role,
      region_order: index,
      mapped_question_id: items.find((item) =>
        item.combined_group_members?.includes(region.question_id),
      )?.question_id ?? region.question_id,
      mapping_status: 'mapped',
      is_confirmed: true,
      multi_region_confirmed: true,
    }))
    const size = { width: card.width, height: card.height }
    return paperMarks(regions, { front: size, back: size }, items)
  })
}

export function paperPageTotal(marks: readonly PaperMark[], role: 'front' | 'back'): number | null {
  const onPage = marks.filter((mark) => mark.page === role)
  if (!onPage.length) return null
  const items = new Map(onPage.flatMap((mark) => mark.items).map((item) => [item.review_item_id, item]))
  // A score spanning both faces cannot be split into per-face scores.
  if (marks.some((mark) => mark.page !== role
    && mark.items.some((item) => items.has(item.review_item_id)))) return null
  let total = 0
  for (const item of items.values()) {
    const score = resolvedItemScore(item)
    if (score === null) return null
    total += score
  }
  return total
}

export function resultIdOf(student: ResultsCenterStudent): number | null {
  const counts = new Map<number, number>()
  for (const item of student.items) {
    if (item.result_id === null) continue
    counts.set(item.result_id, (counts.get(item.result_id) ?? 0) + 1)
  }
  let best: number | null = null
  let bestCount = 0
  for (const [resultId, count] of counts) {
    if (count > bestCount) {
      best = resultId
      bestCount = count
    }
  }
  return best
}

export function scoreStatusLabel(status: ResultsScoreStatus): string {
  return {
    ungraded: '未评分',
    failed: '处理失败',
    ai_review: 'AI 待复核',
    ai_ready: 'AI 已评分',
    teacher_final: '教师已确认',
  }[status]
}

const workspacePromises = new Map<number, Promise<RegionWorkspace>>()

export function regionWorkspaceFor(sessionId: number): Promise<RegionWorkspace> {
  const cached = workspacePromises.get(sessionId)
  if (cached) return cached
  const promise = Promise.resolve().then(() => fetchRegionWorkspace(sessionId))
  workspacePromises.set(sessionId, promise)
  void promise.catch(() => {
    if (workspacePromises.get(sessionId) === promise) {
      workspacePromises.delete(sessionId)
    }
  })
  return promise
}

export function resetRegionWorkspaceCache(): void {
  workspacePromises.clear()
}

export interface StudentPaperData {
  items: (questionId: string) => Promise<ResolvedReviewItem[]>
  rubric: (questionId: string) => Promise<ReviewRubricSection | null>
}

// 一份成绩快照共享加载中的请求与结果；新快照自然使用新缓存。
const dataCaches = new WeakMap<ResultsCenterResponse, StudentPaperData>()
const CACHE_TTL_MS = 60_000
const CACHE_MAX_QUESTIONS = 16

export function studentPaperDataFor(results: ResultsCenterResponse): StudentPaperData {
  const cached = dataCaches.get(results)
  if (cached) return cached
  function loader<T>(load: (qid: string) => Promise<T>): (qid: string) => Promise<T> {
    const entries = new Map<string, { promise: Promise<T>; expires: number }>()
    return (qid) => {
      const entry = entries.get(qid)
      if (entry && entry.expires > Date.now()) return entry.promise
      entries.delete(qid)
      const promise = load(qid)
      entries.set(qid, { promise, expires: Date.now() + CACHE_TTL_MS })
      if (entries.size > CACHE_MAX_QUESTIONS) entries.delete(entries.keys().next().value!)
      void promise.catch(() => {
        if (entries.get(qid)?.promise === promise) entries.delete(qid)
      })
      return promise
    }
  }
  const cache: StudentPaperData = {
    items: loader((qid) => fetchReviewItems(results.session_id, qid, { scope: 'all' })
      .then((items) => items.map(resolveReviewItem))),
    rubric: loader((qid) => fetchReviewRubric(results.session_id, qid)),
  }
  dataCaches.set(results, cache)
  return cache
}

export function invalidateStudentPaperData(results: ResultsCenterResponse): void {
  dataCaches.delete(results)
}

function itemOf(
  student: ResultsCenterStudent,
  questionId: string,
): ResultsCenterItem | null {
  return student.items.find((item) => item.question_id === questionId) ?? null
}

export interface UnexpectedLoss {
  questionId: string
  score: number
  maxScore: number
  /** 本班已给分学生中的满分比例 */
  fullFraction: number
  key: number
}

/**
 * 意外失分的逐题条件：本班满分比例 ≥75%，该生本题未拿满，
 * 且总分得分率不低于本班中位。按 满分比例×失分比例 降序。
 * 传入该生本班的完整学生列表。
 */
export function unexpectedLosses(
  student: ResultsCenterStudent,
  classCompleteStudents: readonly ResultsCenterStudent[],
): UnexpectedLoss[] {
  const rate = studentRate(student)
  const median = medianOf(
    classCompleteStudents
      .map(studentRate)
      .filter((value): value is number => value !== null),
  )
  if (rate === null || median === null || rate < median) return []
  const out: UnexpectedLoss[] = []
  for (const item of student.items) {
    const score = resolvedItemScore(item)
    if (score === null || item.max_score <= 0 || score >= item.max_score) continue
    let resolved = 0
    let full = 0
    for (const peer of classCompleteStudents) {
      if (peer.student_id === student.student_id) continue
      const peerItem = itemOf(peer, item.question_id)
      const peerScore = resolvedItemScore(peerItem)
      if (peerScore === null || peerItem === null) continue
      resolved += 1
      if (peerItem.max_score > 0 && peerScore >= peerItem.max_score) full += 1
    }
    // 学生自己也算在分母里（满分比例 = 本班满分人数 / 已给分人数）
    resolved += 1
    const fullFraction = resolved > 0 ? full / resolved : 0
    if (fullFraction < 0.75) continue
    out.push({
      questionId: item.question_id,
      score,
      maxScore: item.max_score,
      fullFraction,
      key: fullFraction * ((item.max_score - score) / item.max_score),
    })
  }
  return out.sort((left, right) => right.key - left.key)
}
