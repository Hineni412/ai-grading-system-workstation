import type { ResultsCenterResponse } from '../../api/results-center'
import {
  classKeysOf, classRanksOf, combinedGroupMembers, questionRatesFor, scoreStructureFor,
} from './results-overview'

// 与服务端的单次成绩响应同寿命。新终分、换考或重批得到新对象，不按考试 ID 缓存统计。
function buildStats(data: ResultsCenterResponse) {
  const { students, questions } = data
  const classes = classKeysOf(students)
  const groups = combinedGroupMembers(questions, students)
  const members = new Set([...groups.values()].flatMap(group => [...group]))
  const visible = questions.filter(q => !members.has(q.question_id))
  const ids = visible.map(q => q.question_id)
  const byClass = new Map<string, typeof students>()
  for (const student of students) {
    const key = student.class_name ?? ''
    let rows = byClass.get(key)
    if (!rows) byClass.set(key, rows = [])
    rows.push(student)
  }
  const select = (key: string | null) => key === null ? students : byClass.get(key) ?? []
  const rates = new Map<string | null, ReturnType<typeof questionRatesFor>>()
  const structures = new Map<string | null, ReturnType<typeof scoreStructureFor>>()
  function rate(key: string | null) {
    if (!rates.has(key)) rates.set(key, questionRatesFor(select(key), ids))
    return rates.get(key)!
  }
  function structure(key: string | null) {
    if (!structures.has(key)) structures.set(key, scoreStructureFor(select(key), ids))
    return structures.get(key)!
  }
  let index: ReturnType<typeof buildIndex> | undefined
  function buildIndex() {
    return new Map(students.map(s => [s.student_id, new Map(s.items.map(item => [item.question_id, item]))]))
  }
  let ranks: ReturnType<typeof classRanksOf> | undefined
  return {
    classes, groups, visible, select, rate, structure,
    get items() { return index ??= buildIndex() },
    get ranks() { return ranks ??= classRanksOf(students) },
  }
}
const stats = new WeakMap<ResultsCenterResponse, ReturnType<typeof buildStats>>()
export function overviewStats(data: ResultsCenterResponse) {
  let entry = stats.get(data)
  if (!entry) stats.set(data, entry = buildStats(data))
  return entry
}
