import type { ConfigEditorCommand, ConfigEditorEdit } from '../../../api/config-workspace'
import { evidenceError, evidenceInput, pointDraft } from '../scoring-evidence-draft'
import { assemble, same, type Proposal, type Row } from './model'

type Command = Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }>
const fields = ['score','core_goal','required_elements','equivalent_rules','deduction_rules',
  'part_deduction_rules','standard_answer','accepted_answers'] as const

// Construct the entire batch before touching the editor. Structure commands always carry
// the complete question, including unselected parts, from the local editor only.
export function buildDraft(rows: Row[], chosen: Proposal[]) {
  const edits: ConfigEditorEdit[] = []
  const commands: Command[] = []
  const structures = chosen.filter(g => g.structural)
  const ids = new Set(structures.map(g => g.before[0]!.question_id))
  const next = assemble(rows,chosen)
  const originals = new Map(rows.map(r => [r.row_id,r]))
  const byStep = new Map(structures.flatMap(g => g.after.map(r => [r.row_id,g] as const)))

  for (const question_id of ids) {
    const old = rows.filter(r => r.question_id === question_id)
    const version = old.find(r => r.evidence)?.evidence?.version_id
    if (version && old.some(r => r.evidence?.version_id !== version || !r.evidence.points.length)) {
      throw new Error(question_id + ' 的题库判定点关联不完整，请先在「调整结构」中核对。')
    }
    const updated = next.filter(r => r.question_id === question_id)
    const parts = [...new Set(updated.map(r => r.part_id))].map(part_id => {
      const steps = updated.filter(r => r.part_id === part_id).map(row => {
        if (row.score === null || !row.core_goal.trim()) throw new Error(question_id + ' 还有未填写的评分点或分值。')
        const step = {step_id:row.step_id,score:row.score,core_goal:row.core_goal}
        if (!version) return step
        const group = byStep.get(row.row_id)
        const index = group?.after.findIndex(r => r.row_id === row.row_id) ?? 0
        const sources = group ? (index === 0 ? group.before : []) : [originals.get(row.row_id)!]
        const draft = pointDraft(sources.flatMap(r => r.evidence!.points))
        if (group) {
          draft.justification = row.justification ?? ''
          draft.answer_anchor = row.answer_anchor ?? ''
          draft.observable_evidence = row.required_elements.join('；')
          draft.equivalent_rules = row.equivalent_rules ?? []
          draft.counterexamples = row.deduction_rules
          if (index > 0) {
            draft.answer_kind = group.before[0]?.answer_kind ?? 'fixed'
            draft.depends_on = [group.after[index-1]!.step_id]
          }
        } else {
          const before = sources[0]!
          if (!same(row.required_elements,before.required_elements)) draft.observable_evidence = row.required_elements.join('；')
          if (!same(row.equivalent_rules,before.equivalent_rules)) draft.equivalent_rules = row.equivalent_rules ?? []
          if (!same(row.deduction_rules,before.deduction_rules)) draft.counterexamples = row.deduction_rules
        }
        const problem = evidenceError(draft)
        if (problem) throw new Error(question_id + ' 的题库判定条件需要人工确认。' + problem + '请在「调整结构」中处理，或取消勾选该项。')
        return { ...step, source_step_ids:sources.map(r=>r.step_id), evidence:evidenceInput(draft) }
      })
      return { part_id, steps }
    })
    commands.push({ kind:'replace_question_structure', question_id, parts,
      ...(version ? { sync_evidence:{operation_id:crypto.randomUUID().replace(/-/g,''),evidence_version_id:version} } : {}) })
  }

  for (const group of chosen) {
    for (const row of group.after) {
      const before = originals.get(row.row_id)
      const edit: ConfigEditorEdit = { row_id:row.row_id }
      for (const field of fields) {
        if (ids.has(row.question_id) && (field === 'core_goal' || field === 'score')) {
          // Preserve explicit acceptance when the structure command already carries the score.
          if (field === 'score' && before?.manual_score && row.score !== before.score) edit.score = row.score
          continue
        }
        if (!before && !['required_elements','equivalent_rules','deduction_rules'].includes(field)) continue
        const keepRules = group.structural && !!before?.evidence && ['required_elements','deduction_rules'].includes(field)
        if (keepRules || !same(before?.[field],row[field])) Object.assign(edit,{ [field]: row[field] })
      }
      if (typeof edit.score === 'number') edit.suggested_score = true
      if (Object.keys(edit).length > 1) edits.push(edit)
    }
  }
  return { edits, commands }
}
