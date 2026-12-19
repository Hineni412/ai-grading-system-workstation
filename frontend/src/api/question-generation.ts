import { apiClient, type ApiMethod } from './client'
import type { LessonDraft } from './review-lessons'
import type { GenerationTraining } from './question-bank'

export const types = ['单选', '多选', '填空', '判断', '解答'] as const
export type Form = typeof types[number]
export interface Modifier {
  id: string; label: string; hint: string; conflictsWith: string[]; disallowedShifts?: number[]
}
export type FigureTarget = 'stem' | 'explanation'
export type FigureMode = 'auto' | 'required' | 'off'
export const figureModes = { auto: 'AI 判断', required: '必须配图', off: '不配图' } as const
export const figureNames = { stem: '题干图', explanation: '解析图' } as const
export interface MathFigure {
  sha: string; summary: string; issues: string[]; assumptions: string[]; target: FigureTarget
  reference?: string; run: string; instruction: string; spec: Record<string, unknown>
}
export interface Params {
  grade: string; type_mix: Partial<Record<Form, number>>; shift: number; modifiers: string[]
  figure_mode: FigureMode; figure_instruction: string
  goal: string; extra: string; send_figure: boolean; figure_conditions: string
}
export interface Content {
  figures?: Partial<Record<FigureTarget, MathFigure>>
  figureErrors?: Partial<Record<FigureTarget, string>>
  restoreVersion?: number
  type: Form; level: string; stem: string; answer: string; explanation: string
  options: {label: string; text: string}[]; checks: {kind: string; message: string}[]
  knowledgePoints: string[]; needsFigure: boolean; sourceNumber?: string
}
export interface Check {
  training?: GenerationTraining
  passed: boolean; verdict: { blindAnswer: string; diagnosis: string; blindSteps: string }
  pending?: boolean; tags?: {method_tags: string[]; thought_tags: string[]; ability_tags: string[]; math_model_tags: string[]; special_type_tags: string[]; difficulty: number; reason: string}
  evidence?: {parts: { evidence_points: {target: string; fine_term_links: {fine_term_name: string}[]}[] }[]}
}
export interface Target {
  id: string; label: string; count: number; part: string; target_step?: string; correct_requirement?: string
}
export interface BoardCard {
  id: string; x: number; y: number; state: 'bank' | 'draft' | 'kept'; node_id: string; reviewed: number
  question_id: number | null; version: number; parent_id: string | null; parent_version: number | null
  targets: Target[]
  content: Content; result: Check | null; run_id: string | null; slot: number | null
}
interface Routes { general: string; question_generation: string }
interface Usage {
  role: 'general' | 'question_generation' | 'legacy'; model: string; calls: number; tokens: number
  phases: string[]; unreported: number
}
export interface BoardRun {
  usage: Usage[]
  version: number; adopt: boolean; basket: boolean; stage: string | null
  id: string; status: string; card_id: string; calls: number; phase: string
  items: {card_id: string | null; slot: number; kind: string; status: string; error: string | null}[]
}
export interface BoardState {
  cards: BoardCard[]; revision: number; model: string | null; models?: Routes | null; modifiers: Modifier[]; runs: BoardRun[]
  layout: { x?: number; y?: number; zoom?: number; ink?: number[][][] }
}
export interface Source {id: number; preview: string; question_number: string; question_type: string; origin_type: string}
interface LearningContext { target_step?: string; correct_requirement?: string; observed_error: string }
export interface Plan {
  figure_plan?: { stem_figure: FigureMode; explanation_figure: FigureMode; figure_instruction: string }
  id: string; plan_hash: string; slots: string[]; model: string; models: Routes; limit: number; image: string | null
  goal: string; system: string; preview: string; preferences: string; learning?: LearningContext | null
}
export interface History {
  origin: {params: Params; model: string; template: string; upstream: string; created: string; slot: number; learning?: LearningContext | null} | null
  tree: {id: string; question_id: number | null; parent_id: string; parent_version: number; preview: string; head: number}[]
  versions: {version: number; content: Content; review?: {template: string; models?: Routes; usage: Usage[]}}[]
}
function request<T>(path: string, body?: unknown, method: ApiMethod = body ? 'POST' : 'GET') {
  return apiClient.request<T>(path, { method, body, cache: 'no-store', decode: value => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('白板未能读取结果，请刷新')
    return value as T
  } })
}
export function generation<T>(path: string, body?: unknown, method?: ApiMethod) {
  return request<T>('/api/question-generation/' + path, body, method)
}
export async function lessonSource(draft: LessonDraft, itemId: string, stepId = '', errorId = '') {
  const query = new URLSearchParams({ item_id: itemId, class_name: draft.class_name, source_id: draft.source_id, revision: String(draft.revision) })
  if (stepId && errorId) {
    query.set('step_id',stepId)
    query.set('error_id',errorId)
  }
  return request<{card: string; target: string | null}>(`/api/sessions/${draft.session_id}/review-lesson/generation-source?${query}`, {})
}
