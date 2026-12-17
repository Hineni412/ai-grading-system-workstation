import type { Finding, OverviewFindingsData, PriorFinding } from '../../api/overview-findings'
import type { ResultsCenterStudent } from '../../api/results-center'
import { resolvedItemScore } from './results-overview'
import { comparisonFor } from './finding-comparison'
import type { FindingsQuestion } from './overview-findings'

export type Metric = 'people' | 'repeat' | 'count'
export type Cohort = 'all' | 'repeat' | 'same' | 'prior'
export type Axis = 'skill' | 'kind' | 'pair' | 'other'
export interface Group {
  axis: Axis
  title: string
  rows: Finding[]
  students: number[]
  questions: string[]
  repeat: number[]
  same: Finding[]
}
export interface Focus { group: Group; cohort: Cohort }
export interface Selection { questionId: string; fact?: Finding }
export const metrics: Record<Metric, string> = { people: '涉及人数', repeat: '跨题反复', count: '失误次数' }
export const stateNames = { blank: '未作答或全部作废', unfinished: '未做完', unknown: '仅有错答，原因未明', missing: '缺少有效记录' }
export type AnswerState = keyof typeof stateNames

export function groupBy<T, K>(rows: T[], key: (row: T) => K) {
  const buckets = new Map<K, T[]>()
  for (const row of rows) {
    const id = key(row)
    const bucket = buckets.get(id)
    if (bucket) bucket.push(row)
    else buckets.set(id, [row])
  }
  return buckets
}

export const studentIds = (rows: Finding[]) => [...new Set(rows.map(f => f.student_id))]
const questionIds = (rows: Finding[]) => [...new Set(rows.map(f => f.question_id))]
const pairKey = (row: Finding) => JSON.stringify([row.skill?.key, row.kind])
const byStudent = (row: Finding) => row.student_id
const byQuestion = (row: Finding) => row.question_id
export const usable = (f: Finding) => !!comparisonFor(f)

export function currentFindings(data: OverviewFindingsData | null, questions: FindingsQuestion[], students: ResultsCenterStudent[]) {
  const eligible = new Set(questions.filter(q => !q.combinedGroup).map(q => q.questionId))
  const studentsById = new Map(students.map(s => [s.student_id, s]))
  const graded = new Set<number>()
  const losses = new Map<string, Map<number, { score: number; max: number }>>()
  for (const s of students) for (const item of s.items) {
    const score = resolvedItemScore(item)
    if (score === null || item.max_score <= 0) continue
    graded.add(s.student_id)
    if (!eligible.has(item.question_id) || item.combined_group || score >= item.max_score) continue
    let bucket = losses.get(item.question_id)
    if (!bucket) losses.set(item.question_id, bucket = new Map())
    bucket.set(s.student_id, { score, max: item.max_score })
  }
  // 独立请求可能跨过一次教师改分。总览不展示已失效的旧作答或名单。
  function matches(f: Pick<Finding, 'question_id' | 'student_id' | 'score' | 'max_score'>) {
    const item = losses.get(f.question_id)?.get(f.student_id)
    return item !== undefined && Math.abs(item.score - f.score) < 1e-6 && Math.abs(item.max - f.max_score) < 1e-6
  }
  const facts = data?.facts.filter(matches) ?? []
  const states = groupBy(data?.statuses.filter(matches) ?? [], s => s.question_id)
  const byItem = groupBy(facts, byQuestion)
  const current = groupBy(facts, byStudent)
  const history = groupBy(data?.history.filter(p => current.get(p.student_id)?.some(f => f.kind === p.kind)) ?? [], p => p.kind)
  const statuses = new Map<string, Map<AnswerState, ResultsCenterStudent[]>>()
  for (const [qid, scores] of losses) {
    const known = new Set(studentIds(byItem.get(qid) ?? []))
    const labels = new Map(states.get(qid)?.map(s => [s.student_id, s.state]))
    const missing = [...scores.keys()].filter(id => !known.has(id)).map(id => studentsById.get(id)!)
    statuses.set(qid, groupBy(missing, s => labels.get(s.student_id) ?? 'missing'))
  }
  return { facts, byItem, studentsById, losses, statuses, history, size: graded.size }
}
export type FindingScope = ReturnType<typeof currentFindings>

function repeated(rows: Finding[]) {
  return [...groupBy(rows, byStudent)].filter(([, items]) => questionIds(items).length >= 2).map(([id]) => id)
}

function makeGroup(axis: Axis, title: string, rows: Finding[]): Group {
  const repeat = axis === 'other' ? [] : repeated(rows)
  const same: Finding[] = []
  if (repeat.length && (axis === 'skill' || axis === 'kind')) {
    for (const set of groupBy(rows.filter(f => f.skill), f => JSON.stringify([f.student_id, pairKey(f)])).values()) {
      if (questionIds(set).length >= 2) same.push(...set)
    }
  }
  return { axis, title, rows, students: studentIds(rows), questions: questionIds(rows), repeat, same }
}
export function value(g: Group, metric: Metric) {
  return metric === 'people' ? g.students.length : metric === 'repeat' ? g.repeat.length : g.rows.length
}
export function rank(groups: Group[], metric: Metric) {
  return groups.filter(g => value(g, metric)).sort((a, b) =>
    value(b, metric) - value(a, metric) || b.students.length - a.students.length
    || b.rows.length - a.rows.length || a.title.localeCompare(b.title, 'zh-CN'))
}
export function axes(rows: Finding[]) {
  const linked = rows.filter(r => r.skill)
  const skills = [...groupBy(linked, r => r.skill!.key).values()].map(rs => makeGroup('skill', rs[0]!.skill!.label, rs))
  const kinds = [...groupBy(rows, r => r.kind).values()].map(rs => makeGroup('kind', rs[0]!.kind, rs))
  const pairs = [...groupBy(linked, pairKey).values()].map(rs =>
    makeGroup('pair', rs[0]!.skill!.label + ' × ' + rs[0]!.kind, rs))
  const other = makeGroup('other', '未直接关联关键步骤', rows.filter(f => !f.skill))
  const series = rank(skills, 'repeat')[0]
  const single = rank(kinds.filter(g => g.questions.length === 1 && g.students.length > 1), 'people')[0]
  return { skills, kinds, pairs, other, series, single }
}
export type Axes = ReturnType<typeof axes>

export function commonGoal(group: Group) {
  const steps = groupBy(group.rows.filter(f => f.step !== null && f.goal && f.goal.length <= 20), f => f.step)
  const common = [...steps.values()].find(rs => studentIds(rs).length === group.students.length)
  return common?.[0]?.goal.replace(/[。]+$/, '')
}

export function cohortRows({ group, cohort }: Focus, prior: PriorFinding[]) {
  if (cohort === 'same') return group.same
  if (cohort === 'all') return group.rows
  const ids = new Set(cohort === 'prior' ? prior.map(h => h.student_id) : group.repeat)
  return group.rows.filter(r => ids.has(r.student_id))
}

export function facets(group: Group, rows: Finding[]) {
  if (group.axis === 'pair') return []
  if (group.axis === 'kind' && questionIds(rows).length === 1) {
    return rank([...groupBy(rows, f => f.step).values()].map(rs => {
      const row = rs[0]!
      const label = row.step === null ? '未定位到评分步骤' : '第 ' + (row.step + 1) + ' 步　' + row.goal
      return makeGroup('pair', label, rs)
    }), 'people')
  }
  const { skills, kinds, other } = axes(rows)
  return rank(group.axis === 'kind' ? [...skills, other] : kinds, 'people')
}

// 同一学生在两题分别有多个失分步骤时，每对题仍只计这个学生一次。
export function bestPair(rows: Finding[], exact: boolean) {
  type Match = { questions: string[]; count: number; same: number; rows: Finding[] }
  const matches = new Map<string, Match>()
  const aligned = (a: Finding, b: Finding) => a.skill && a.skill.key === b.skill?.key && a.kind === b.kind
  for (const items of groupBy(rows, byStudent).values()) {
    const sets = groupBy(items, byQuestion)
    const ids = [...sets.keys()].sort()
    for (const [i, a] of ids.entries()) for (const b of ids.slice(i + 1)) {
      const left = sets.get(a)!, right = sets.get(b)!
      const same = left.some(x => right.some(y => aligned(x, y)))
      if (exact && !same) continue
      const key = JSON.stringify([a, b])
      let pair = matches.get(key)
      if (!pair) {
        pair = { questions: [a, b], count: 0, same: 0, rows: [] }
        matches.set(key, pair)
      }
      pair.count++
      if (same) pair.same++
      if (exact) pair.rows.push(...left.filter(x => right.some(y => aligned(x, y))), ...right.filter(x => left.some(y => aligned(x, y))))
      else pair.rows.push(...left, ...right)
    }
  }
  return [...matches.values()].filter(p => p.count > 1).sort((a, b) => b.count - a.count || b.same - a.same
    || a.questions.join().localeCompare(b.questions.join(), 'zh-CN', { numeric: true }))[0]
}

function priority(r: Finding) {
  return (usable(r) ? 10000 : r.ink ? 5000 : 0) + (r.note ? 100 : 0) - Math.min(1000, Math.abs(r.ink.length - 22))
}

export function evidenceByStudent(rows: Finding[], same = false) {
  return [...groupBy(rows, byStudent)].map(([id, items]) => {
    const sorted = items.sort((a, b) => priority(b) - priority(a))
    const best = [...groupBy(sorted, byQuestion).values()].map(rs => rs[0]!)
    const first = best[0]!
    const partner = same && sorted.find(r => r.question_id !== first.question_id && pairKey(r) === pairKey(first))
    const front = partner ? [first, partner, ...best.slice(1).filter(r => r.question_id !== partner.question_id)] : best
    return { id, rows: [...front, ...sorted.filter(r => !front.includes(r))], questions: best.length,
      score: front.slice(0, 2).reduce((v, r) => v + priority(r), 0) }
  }).sort((a, b) => b.score - a.score || b.questions - a.questions || a.id - b.id)
}

export function lectureGroups(rows: Finding[]) {
  const groups = groupBy(rows, f => f.group === null ? JSON.stringify([f.step, f.kind]) : String(f.group))
  return [...groups.values()].map(set => {
    const first = set[0]!
    const examples = [...groupBy(set, byStudent).values()].map(rs => rs.sort((a, b) => priority(b) - priority(a))[0]!)
      .sort((a, b) => priority(b) - priority(a))
    return { rows: set, examples, title: first.title || first.kind, goal: first.title ? '' : first.goal }
  }).sort((a, b) => b.examples.length - a.examples.length)
}
