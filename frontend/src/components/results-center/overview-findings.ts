import type { CauseOverview, CauseTheme } from '../../api/cause-overview'
import type { ResultsCenterItem, ResultsCenterStudent } from '../../api/results-center'
import { classRanksOf, isCompleteStudent, resolvedItemScore, type ScoreStructure } from './results-overview'

export interface FindingsQuestion {
  questionId: string
  primaryType: string | null
  rate: number | null
  structure: ScoreStructure
}

export interface AnswerSample {
  student: ResultsCenterStudent
  item: ResultsCenterItem
}

export function frequentLosses(rows: FindingsQuestion[]) {
  return rows.filter(q => q.rate !== null && q.structure.partial + q.structure.zero > 0)
    .sort((a, b) => (b.structure.partial + b.structure.zero) - (a.structure.partial + a.structure.zero))
    .slice(0, 2)
}

export function questionCauses(themes: CauseTheme[], qid: string, students: ResultsCenterStudent[]) {
  const samples = new Map<number, AnswerSample>()
  for (const student of students) {
    const item = student.items.find(entry => entry.question_id === qid)
    const score = resolvedItemScore(item)
    if (item && score !== null && score < item.max_score) samples.set(student.student_id, { student, item })
  }
  return themes.flatMap(theme => theme.manifestations.flatMap(m => {
    const q = m.questions.find(entry => entry.question_id === qid)
    if (!q) return []
    // 兼容旧服务：同主题在本题只有这一种表现时，主题成员即为表现成员。
    const ids = q.student_ids ?? (theme.questions.find(t => t.question_id === qid)?.count === q.count
      ? theme.students.filter(s => s.question_ids.includes(qid)).map(s => s.student_id) : [])
    const members = ids.flatMap(id => {
      const sample = samples.get(id)
      return sample ? [sample] : []
    })
    if (!members.length) return []
    return [{ reason: m.reason, count: members.length, sample: members[0]!, theme }]
  })).sort((a, b) => b.count - a.count).slice(0, 2)
}

export function repeatedThemes(overview: CauseOverview | null, ids: Set<number>) {
  const themes = overview?.categories.flatMap(category => category.themes) ?? []
  const repeated = themes.map(theme => {
    const people = theme.students.filter(s => ids.has(s.student_id))
    return { theme, people,
      within: people.filter(s => s.question_ids.length >= 2),
      earlier: people.filter(s => s.earlier.length > 0),
    }
  })
  const within = repeated.filter(t => t.within.length).sort((a,b) => b.within.length-a.within.length)[0]
  const earlier = repeated.filter(t => t.earlier.length).sort((a,b) => b.earlier.length-a.earlier.length)[0]
  return [
    ...(within ? [{ theme: within.theme, members: within.within, label: '本场至少两题反复' }] : []),
    ...(earlier ? [{ theme: earlier.theme, members: earlier.earlier, label: '以前考试也出现过' }] : []),
  ]
}

export function standoutAnswer(students: ResultsCenterStudent[], questions: FindingsQuestion[], frequent: FindingsQuestion[]) {
  const classes = new Map<string, ResultsCenterStudent[]>()
  const allowed = new Set(questions.map(q => q.questionId))
  const priority = new Set(frequent.map(q => q.questionId))
  for (const s of students.filter(isCompleteStudent)) {
    const key = s.class_name ?? ''
    if (!classes.has(key)) classes.set(key, [])
    classes.get(key)!.push(s)
  }
  let best: (AnswerSample & { reason: string; priority: number }) | null = null
  for (const peers of classes.values()) {
    const ranks = classRanksOf(peers)
    const stats = new Map<string, { full: number; scored: number }>()
    for (const s of peers) for (const item of s.items) {
      const score = resolvedItemScore(item)
      if (score === null || item.max_score <= 0 || !allowed.has(item.question_id)) continue
      const counts = stats.get(item.question_id) ?? { full: 0, scored: 0 }
      counts.scored++
      if (score >= item.max_score) counts.full++
      stats.set(item.question_id, counts)
    }
    for (const student of peers) for (const item of student.items) {
      const score = resolvedItemScore(item)
      const counts = stats.get(item.question_id)
      if (score === null || !counts || item.max_score <= 0) continue
      const alternative = item.alternative_solution_detected && score >= item.max_score / 2
      const rank = ranks.get(student.student_id)
      const rare = score >= item.max_score && rank && rank.rank > rank.size / 2 && counts.full / counts.scored <= .3
      if (!alternative && !rare) continue
      const weight = Number(priority.has(item.question_id)) * 2 + Number(Boolean(alternative))
      if (best && best.priority >= weight) continue
      best = { student, item, priority: weight, reason: alternative
        ? '批改记录标记了参考答案以外的解法'
        : `本次总分在班内后半区，本题同班 ${counts.scored} 名已给分学生中仅 ${counts.full} 人满分` }
    }
  }
  return best
}
