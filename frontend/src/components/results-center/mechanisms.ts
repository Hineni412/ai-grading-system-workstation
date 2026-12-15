import type { CauseOverview, CauseOverviewCategory } from '../../api/cause-overview'

const stateLabels = new Set(['未作答/全部作废', '做了一半没做完', '仅有错答，过程原因未明'])
export function isAnswerState(label: string) {
  return stateLabels.has(label)
}

export function isMechanism(theme: { theme: string }) {
  return !isAnswerState(theme.theme)
}

export function splitCategories(categories: CauseOverviewCategory[]) {
  const states = categories.flatMap(c => c.themes.filter(t => !isMechanism(t)))
  const ranked = categories.flatMap(c => {
    const themes = c.themes.filter(isMechanism)
    const student_count = new Set(themes.flatMap(t => t.students.map(s => s.student_id))).size
    return themes.length ? [{ ...c, themes, student_count }] : []
  })
  return { states, ranked }
}

export function repeatStudents(rows: CauseOverview['repeat_students']) {
  return rows.flatMap(s => {
    const repeated = s.themes.filter(t => isMechanism(t) && (t.question_ids.length >= 2 || t.earlier.length))
    const within_count = repeated.filter(t => t.question_ids.length >= 2).length
    const cross_count = repeated.filter(t => t.earlier.length).length
    return repeated.length ? [{ ...s, repeated, within_count, cross_count }] : []
  }).sort((a, b) => b.cross_count - a.cross_count || b.within_count - a.within_count)
}
