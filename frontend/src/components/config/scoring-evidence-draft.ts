import type { EditorEvidenceLink, EditorEvidencePoint, ScoringEvidenceInput } from '../../api/config-evidence'
import type { ConfigEditorRow, ManualScoringStepInput } from '../../api/config-workspace'

export interface EvidenceLinkChoice {
  key: string
  name: string
  options: EditorEvidenceLink[]
  selected: number | null
}

export interface EvidenceDraft {
  pointIds: string[]
  justification: string
  answer_anchor: string
  observable_evidence: string
  depends_on: string[]
  equivalent_rules: string[]
  counterexamples: string[]
  answer_kind: 'fixed' | 'conditions' | ''
  linkChoices: EvidenceLinkChoice[]
  skillChoice: string | null
}

export interface ScoringStepDraft {
  step_id: string
  score: number | null
  core_goal: string
  source_step_ids: string[]
  evidence: EvidenceDraft | null
}

export interface ScoringPartDraft { part_id: string; steps: ScoringStepDraft[] }

const unique = (values: string[]): string[] => [...new Set(values)]

function joinedField(points: EditorEvidencePoint[], key: 'justification' | 'answer_anchor' | 'observable_evidence'): string {
  const texts = unique(points.map(point => point[key].trim()).filter(Boolean))
  if (texts.length < 2) return texts[0] ?? ''
  return points.filter(point => point[key].trim())
    .map(point => `【${point.target}】${point[key]}`).join('\n')
}

export function pointDraft(points: EditorEvidencePoint[]): EvidenceDraft {
  const choices = new Map<string, EvidenceLinkChoice>()
  for (const link of points.flatMap(point => point.links)) {
    let choice = choices.get(link.stable_key)
    if (!choice) {
      choice = { key: link.stable_key, name: link.name, options: [], selected: 0 }
      choices.set(link.stable_key, choice)
    }
    if (!choice.options.some(option => option.role === link.role && option.weight === link.weight)) {
      choice.options.push({ ...link })
    }
    if (choice.options.length > 1) choice.selected = null
  }
  const skills = [...choices.values()].filter(choice => choice.key.startsWith('sk_')
    && choice.options.some(option => option.role === 'direct'))
  const kinds = unique(points.map(point => point.answer_kind))
  const kind = kinds[0]
  const internal = new Set(points.map(point => point.point_id))
  return {
    pointIds: points.map(point => point.point_id),
    justification: joinedField(points, 'justification'),
    answer_anchor: joinedField(points, 'answer_anchor'),
    observable_evidence: joinedField(points, 'observable_evidence'),
    depends_on: unique(points.flatMap(point => point.depends_on)).filter(id => !internal.has(id)),
    equivalent_rules: unique(points.flatMap(point => point.equivalent_rules.map(rule => points.length > 1
      ? `仅适用于「${point.target}」：${rule}` : rule))),
    counterexamples: unique(points.flatMap(point => point.counterexamples.map(rule => points.length > 1
      ? `仅适用于「${point.target}」：${rule}` : rule))),
    answer_kind: kinds.length > 1 ? '' : kind === 'conditions' ? 'conditions' : 'fixed',
    linkChoices: [...choices.values()],
    skillChoice: skills.length > 1 ? null : skills[0]?.key ?? '',
  }
}

export function evidenceLinks(draft: EvidenceDraft): EditorEvidenceLink[] {
  return draft.linkChoices.flatMap(choice => {
    const link = choice.selected === null ? undefined : choice.options[choice.selected]
    if (!link || (link.stable_key.startsWith('sk_') && link.role === 'direct'
      && draft.skillChoice !== link.stable_key)) return []
    return [{ ...link }]
  })
}

export function evidenceError(draft: EvidenceDraft): string {
  if (draft.linkChoices.some(choice => choice.selected === null)) return '请选择冲突关联的保留方式。'
  if (draft.skillChoice === null) return '请选择合并后的关键步骤，或选择暂不关联。'
  if (!draft.answer_kind) return '请选择合并后的答案判定方式。'
  if (!draft.justification.trim() || !draft.answer_anchor.trim() || !draft.observable_evidence.trim()) {
    return '请补全判定依据、参考结果和达成条件。'
  }
  return ''
}

export function evidenceInput(draft: EvidenceDraft): ScoringEvidenceInput {
  if (draft.answer_kind === '') throw new Error('请选择答案判定方式。')
  return {
    justification: draft.justification.trim(), answer_anchor: draft.answer_anchor.trim(),
    observable_evidence: draft.observable_evidence.trim(), depends_on: [...draft.depends_on],
    equivalent_rules: [...draft.equivalent_rules], counterexamples: [...draft.counterexamples],
    answer_kind: draft.answer_kind,
    links: evidenceLinks(draft).map(({ stable_key, role, weight }) => ({ stable_key, role, weight })),
  }
}

export function stepDraft(row: ConfigEditorRow, scoreReviewRequired: boolean): ScoringStepDraft {
  return {
    step_id: row.step_id,
    score: scoreReviewRequired ? 0 : row.score,
    core_goal: row.core_goal,
    source_step_ids: [row.step_id],
    evidence: row.evidence ? pointDraft(row.evidence.points) : null,
  }
}

export function mergeStepDrafts(steps: ScoringStepDraft[], stepId: string): ScoringStepDraft {
  const points: EditorEvidencePoint[] = steps.flatMap(step => {
    const draft = step.evidence
    if (!draft) return []
    return [{
      point_id: draft.pointIds[0] ?? step.step_id, target: step.core_goal,
      ...evidenceInput(draft), links: evidenceLinks(draft),
    }]
  })
  const draft = points.length ? pointDraft(points) : null
  if (draft) {
    draft.pointIds = unique(steps.flatMap(step => step.evidence?.pointIds ?? []))
    draft.depends_on = draft.depends_on.filter(id => !draft.pointIds.includes(id))
  }
  return {
    step_id: stepId,
    score: steps.some(step => step.score === null) ? null : steps.reduce((total, step) => total + (step.score ?? 0), 0),
    core_goal: `以下要求均满足：\n${steps.map(step => step.core_goal).join('\n')}`,
    source_step_ids: unique(steps.flatMap(step => step.source_step_ids)),
    evidence: draft,
  }
}

export function evidenceSignature(parts: ScoringPartDraft[]): string {
  return JSON.stringify(parts.map(part => ({ part_id: part.part_id,
    steps: part.steps.map(step => ({ step_id: step.step_id, core_goal: step.core_goal,
      source_step_ids: step.source_step_ids, evidence: step.evidence })) })))
}

export function restoredStep(input: ManualScoringStepInput, rows: ConfigEditorRow[]): ScoringStepDraft {
  const sourceIds = input.source_step_ids ?? [input.step_id]
  const originalPoints = rows.filter(row => sourceIds.includes(row.step_id))
    .flatMap(row => row.evidence?.points ?? [])
  const names = new Map(originalPoints.flatMap(point => point.links).map(link => [link.stable_key, link.name]))
  let evidence = originalPoints.length ? pointDraft(originalPoints) : null
  if (input.evidence) {
    evidence = pointDraft([{
      ...input.evidence, target: input.core_goal, point_id: originalPoints[0]?.point_id ?? input.step_id,
      links: input.evidence.links.map(link => ({ ...link, name: names.get(link.stable_key) ?? link.stable_key })),
    }])
    evidence.pointIds = originalPoints.map(point => point.point_id)
  }
  return { step_id: input.step_id, score: input.score, core_goal: input.core_goal,
    source_step_ids: [...sourceIds], evidence }
}
