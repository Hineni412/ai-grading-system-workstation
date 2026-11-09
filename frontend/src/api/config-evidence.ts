import { hasExactKeys, isFiniteNumber, isRecord, isStringArray } from './validation'

export interface EditorEvidenceLink {
  stable_key: string
  name: string
  role: 'direct' | 'supporting_prerequisite'
  weight: number
}

export interface EditorEvidencePoint {
  point_id: string
  target: string
  justification: string
  answer_anchor: string
  observable_evidence: string
  depends_on: string[]
  equivalent_rules: string[]
  counterexamples: string[]
  answer_kind: 'fixed' | 'conditions'
  links: EditorEvidenceLink[]
}

export interface EditorEvidence {
  version_id: string
  part_id: string
  points: EditorEvidencePoint[]
  operation_id?: string | null
}

export type ScoringEvidenceInput = Omit<EditorEvidencePoint, 'point_id' | 'target' | 'links'> & {
  links: Omit<EditorEvidenceLink, 'name'>[]
}

function isEvidenceLink(value: unknown): value is EditorEvidenceLink {
  return isRecord(value) && hasExactKeys(value, ['stable_key', 'name', 'role', 'weight'])
    && typeof value.stable_key === 'string' && typeof value.name === 'string'
    && (value.role === 'direct' || value.role === 'supporting_prerequisite')
    && isFiniteNumber(value.weight) && value.weight >= 0
}

function isEvidencePoint(value: unknown): value is EditorEvidencePoint {
  return isRecord(value) && hasExactKeys(value, [
    'point_id', 'target', 'justification', 'answer_anchor', 'observable_evidence',
    'depends_on', 'equivalent_rules', 'counterexamples', 'answer_kind', 'links',
  ]) && ['point_id', 'target', 'justification', 'answer_anchor', 'observable_evidence']
    .every(key => typeof value[key] === 'string')
    && isStringArray(value.depends_on) && isStringArray(value.equivalent_rules)
    && isStringArray(value.counterexamples)
    && (value.answer_kind === 'fixed' || value.answer_kind === 'conditions')
    && Array.isArray(value.links) && value.links.every(isEvidenceLink)
}

export function isEditorEvidence(value: unknown): value is EditorEvidence {
  return isRecord(value) && hasExactKeys(value, ['version_id', 'part_id', 'points',
    ...('operation_id' in value ? ['operation_id'] : []),
  ])
    && typeof value.version_id === 'string' && typeof value.part_id === 'string'
    && (value.operation_id === undefined || value.operation_id === null || typeof value.operation_id === 'string')
    && Array.isArray(value.points) && value.points.every(isEvidencePoint)
}
