import type { Finding, OverviewFindingsData } from '../../api/overview-findings'
import type { ResultsCenterResponse } from '../../api/results-center'
import type { RecentSessionSummary, TrainingCheck } from '../../api/workbench'
import {
  combinedGroupMembers, combinedMemberMap, groupRateFor, groupStructureFor,
  isCompleteStudent, OVERVIEW_BANDS, questionRatesFor, scoreStructureFor, summarizeStudents,
} from '../results-center/results-overview'
import { axes, currentFindings, groupBy, rank, studentIds, usable, type FindingScope } from '../results-center/finding-groups'
import { examHasResults, gradingAllowsCompletion } from './workbench-home'

export function finishedExam({ session, progress: p, review }: RecentSessionSummary) {
  if (!examHasResults(session, p) || !p.matched_papers || review.item_count) return false
  return session.kind === 'zhixue_import' || (gradingAllowsCompletion(session.grading_state)
    && p.graded_papers === p.matched_papers && !p.failed_papers && !p.incomplete_papers
    && !p.grading_papers && !p.scan_issue_students && !p.unmatched_papers)
}

export function reportFor(data: ResultsCenterResponse) {
  const students = data.students.filter(s => isCompleteStudent(s) && s.max_score > 0)
  const summary = summarizeStudents(students, null)
  const bands = [...OVERVIEW_BANDS].reverse().map(band => ({
    ...band, count: summary.bandCounts[band.id],
  }))
  const groups = combinedGroupMembers(data.questions, data.students)
  const members = combinedMemberMap(groups)
  const ids = data.questions.map(q => q.question_id)
  const rates = questionRatesFor(students, ids)
  const structures = scoreStructureFor(students, ids)
  const questions = data.questions.filter(q => !members.has(q.question_id)).map(q => {
    const id = q.question_id
    const group = groups.get(id)
    return {
      questionId: id, combinedGroup: !!group, primaryType: null, questionType: null,
      max: q.max_score, rate: group ? groupRateFor(students, id, group) : rates.get(id) ?? null,
      structure: group ? groupStructureFor(students, id, group) : structures.get(id)!,
    }
  }).filter(q => q.rate !== null)
  return { students, summary, bands, questions, max: data.summary.max_score, session: data.session_id }
}

export type ExamReport = ReturnType<typeof reportFor>

export function questionLabel(id: string) {
  return id.replace(/^Q(?=\d)/i, '').replace(/\(P(\d+)\)$/i, '（$1）')
}

function choice(rows: Finding[], repeat: number[] = [], expectedRepeat = 0) {
  const first = rows[0]!
  const named = first.title && rows.every(r => r.title === first.title)
  const skill = first.skill && rows.every(r => r.skill?.key === first.skill?.key) ? first.skill : null
  const goal = first.goal && rows.every(r => r.goal === first.goal) ? first.goal : ''
  const focus = skill?.label || goal || (first.step === null ? '' : '第 ' + (first.step + 1) + ' 步')
  const title = named ? first.title : [focus, first.kind].filter(Boolean).join(' · ')
  const byQuestion = groupBy(rows, r => r.question_id)
  const questions = [...byQuestion.keys()].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  const examples = questions.map(id => {
    const group = byQuestion.get(id)!
    return group.find(usable) ?? group.find(f => f.ink) ?? group[0]!
  })
  const evidenceCount = studentIds(rows.filter(usable)).length
  return { title, rows, skill, repeat, expectedRepeat, examples, questions, students: studentIds(rows), evidenceCount }
}
export type Cause = ReturnType<typeof choice>

export function followGroups(data: Highlights, checks: TrainingCheck[]) {
  const cause = data.follow
  const byStudent = new Map(checks.filter(c => c.skill === cause?.skill?.key).map(c => [c.student_id, c]))
  const people = (cause?.students ?? []).map(id => {
    const check = byStudent.get(id)
    return { id, student: data.scope.studentsById.get(id)!, date: check?.date,
      status: check ? check.met ? 'met' : 'unmet' : 'missing' }
  })
  return [{ key: 'met', label: '已达成' }, { key: 'unmet', label: '未达成' }, { key: 'missing', label: '暂无新证据' }]
    .map(g => ({ ...g, members: people.filter(p => p.status === g.key) }))
}

// 返回首页时重新匹配当前数据，不依赖错因的推荐顺序或旧对象的引用。
export function causeKey(cause: Cause) {
  const row = cause.rows[0]!
  return JSON.stringify(cause.repeat.length ? ['repeat', cause.skill?.key, row.kind]
    : [row.question_id, row.kind, row.step, row.group])
}

export interface BannerPosition { slide?: string; paused: boolean; question?: string }
export interface EvidencePosition {
  cause?: string
  question?: string
  student?: number
  expanded?: boolean
  openRecords?: number[]
  listTop?: number
  recordsTop?: number
}

export const repeatMinimum = 5
export const singleMinimum = 8
export const candidateMinimum = 5

// 按班、按题固定失分名单和出现该错因的人数。在失分者中随机分配错因时，
// 逐题更新每个人零次、恰好一次的概率，余下的就是跨题反复的概率。
function repeatBaseline(scope: FindingScope, rows: Finding[]) {
  const odds = new Map<number, { none: number; once: number }>()
  for (const [qid, facts] of groupBy(rows, f => f.question_id)) {
    const affected = new Set(facts.map(f => f.student_id))
    const lost = [...scope.losses.get(qid)!.keys()]
    const classes = groupBy(lost, id => scope.studentsById.get(id)!.class_name || '未分班')
    for (const members of classes.values()) {
      const p = members.filter(id => affected.has(id)).length / members.length
      if (!p) continue
      for (const id of members) {
        const { none, once } = odds.get(id) ?? { none: 1, once: 0 }
        odds.set(id, { none: none * (1 - p), once: once * (1 - p) + none * p })
      }
    }
  }
  let expected = 0, variance = 0
  for (const { none, once } of odds.values()) {
    const p = Math.max(0, 1 - none - once)
    expected += p
    variance += p * (1 - p)
  }
  // 期望可直接相加。逐人方差之和只用于估算波动，作为推荐规则，不作显著性检验。
  return { expected, upper: expected + 2 * Math.sqrt(variance) }
}

function evidenceFirst(a: Cause, b: Cause) {
  return b.evidenceCount - a.evidenceCount || b.students.length - a.students.length
}

function alreadyCovered(pick: Cause, other: Cause) {
  const first = pick.rows[0]!, row = other.rows[0]!
  return !pick.repeat.length && first.group !== null && first.group === row.group
    && first.question_id === row.question_id && first.kind === row.kind
    && other.students.every(id => pick.students.includes(id))
}

export function highlights(data: OverviewFindingsData, report: ExamReport) {
  const scope = currentFindings(data, report.questions, report.students)
  // 只有直接关联的同一关键步骤和同一失误机制才可跨题。题内的归类编号只在本题有效。
  const repeated: Cause[] = []
  for (const g of rank(axes(scope.facts).pairs, 'repeat')) {
    if (g.repeat.length < repeatMinimum || repeated.length === 2) break
    const baseline = repeatBaseline(scope, g.rows)
    if (g.repeat.length > baseline.upper) repeated.push(choice(g.rows, g.repeat, baseline.expected))
  }
  // 未入选的跨题记录仍可构成有意义的单题提醒。
  const covered = new Set(repeated.flatMap(c => c.rows))
  const singles = [...groupBy(scope.facts.filter(r => !covered.has(r) && (r.step !== null || r.group !== null)),
    r => JSON.stringify([r.question_id, r.step, r.kind, r.group])).values()]
    .map(rows => choice(rows)).filter(c => c.students.length > 1)
    .sort(evidenceFirst)
  // 同一题的同一归类可能落在多个评分步骤。各步单独达标，名单已覆盖时不重复占位。
  const picks = [...repeated]
  for (const c of singles) {
    if (picks.length === 2) break
    if (c.students.length >= singleMinimum && !picks.some(p => alreadyCovered(p, c))) picks.push(c)
  }
  const candidate = picks.length ? undefined : singles.find(c =>
    c.students.length >= candidateMinimum && c.students.length < singleMinimum && c.evidenceCount * 2 >= c.students.length)
  const suggested = candidate ? [candidate] : picks
  const suggestedQuestions = new Set(suggested.flatMap(c => c.questions))
  const smallGroups = singles.filter(c => c.students.length < singleMinimum)
    .sort((a, b) => b.students.length - a.students.length)
  const losses = [...scope.statuses].map(([id, states]) => {
    const known = studentIds(scope.byItem.get(id) ?? []).length
    const unknown = [...states.values()].reduce((n, list) => n + list.length, 0)
    const small = smallGroups.find(c => c.questions[0] === id)
    return { id, known, unknown, states, total: known + unknown, small }
  }).filter(q => !suggestedQuestions.has(q.id)).sort((a, b) => b.total - a.total)
  // 先找有小组证据的题，让分布和跟进名单彼此对应。只有失分人数多并不能支持全班讲评。
  const spread = losses.find(q => q.small && q.unknown >= q.known)
    ?? losses.find(q => q.small) ?? losses.find(q => q.unknown >= q.known && q.unknown > 0)
  const small = spread?.small
  const follow = [...suggested, ...singles].find(c => c.skill) ?? suggested[0] ?? singles[0]
  return { scope, picks, candidate, suggested, small, spread, follow }
}
export type Highlights = ReturnType<typeof highlights>
