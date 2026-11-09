import { apiClient } from './client'
import { decodeJobResponse } from './jobs'
import { isRecord } from './validation'

export interface LessonSample { key: string; label: string; crop: string | null; score: number; max: number; band?: string }
export interface LessonErrorCard {
  id: string; source: string; predicted: boolean; title: string; category: string
  count: number | null; denominator: number | null; details: string[]
  transcript_html: string; fix_html: string; samples: LessonSample[]
  included: boolean; focus: number[] | null; added?: boolean; step?: string
}
export interface LessonStep {
  id: string; evidence_point_ids: string[]; part_no: number
  prompt_html: string; task_html: string; hint_html: string; results_html: string[]
  title?: string
  counts: Record<string, number> | null; keys: { key: string; name: string }[]
  errors: LessonErrorCard[]
}
export interface LessonPart { key: string; label: string; included: boolean; steps: LessonStep[] }
export interface LessonDistGroup { answer: string; answer_html: string; count: number; blank: boolean; note: { category: string; pattern: string; explanation: string } | null }
export interface LessonItem {
  id: string; label: string; kind: string; max: number; rate: number | null
  attempts: number; lost: number; bank_id: number | null
  stem_html: string; type_key: string; type_display: string; notice: string
  answer_html: string; parts: LessonPart[]; errors_unplaced: LessonErrorCard[]
  distribution: { correct: number; total: number; answer_html: string; groups: LessonDistGroup[] } | null
  blank_line: { blank: number; review: number }
  crop_pool: LessonSample[]
}
export interface LessonCard {
  id: string; label: string; number: number; items: LessonItem[]
  arranged: boolean; tier: '精讲' | '略讲' | '不讲'; tier_estimated: boolean
  rate: number | null; of: number; not_full: number
  stems: string[]; answer_html: string; summary_html: string; bank_id: number | null
  type_key: string; type_display: string; key_steps: string[]
  key_names: Record<string, string>; kind: string; links: string[]
  figures_q: { role: string; src: string }[]; figures_a: { role: string; src: string }[]
  assets?: Record<string, string>; has_solution?: boolean; solution_html?: string
}
export interface LessonBlock { id: string; volume: string; title: string; cards: string[]; rate: number | null; kind: string }
export interface LessonDeck {
  view: 'chapter' | 'paper'
  views: { chapter: LessonBlock[]; paper: LessonBlock[] }
  cards: Record<string, LessonCard>; card_order: string[]
  data_level: { step_records?: boolean; transcripts?: boolean; causes?: boolean; options?: boolean; scans?: boolean; notices: string[] }
  assets?: Record<string, string>
}
export interface LessonDraft {
  session_id: number; class_name: string; class_names: string[]; title: string
  student_count: number; revision: number; saved_at: string; source_id: string
  format: string; source_version: unknown; plan: LessonPlan
}
export interface LessonState { draft: LessonDraft | null; deck: LessonDeck | null; source_changed: boolean; can_restore_refresh: boolean; legacy_draft: boolean }
export interface LessonRefresh { unchanged?: boolean; source_id: string; cards_before: number; cards_after: number; errors_to_review: number }
export interface LessonCardContent { figures_q: { role: string; src: string }[]; figures_a: { role: string; src: string }[]; assets?: Record<string, string> }

/* ---------- plan ---------- */

export interface PlanStep { prompt_html: string; hint_html: string; task_html: string; results_html: string[] }
export interface PlanError { included: boolean; sample: string | null; focus: number[] | null; title: string; transcript_html: string; details: string[]; fix_html: string }
export interface PlanAdded { id: string; step: string; key: string; included: boolean; focus: number[] | null; title: string }
export interface PlanItem { parts: Record<string, boolean>; steps: Record<string, PlanStep>; errors: Record<string, PlanError>; added: PlanAdded[] }
export interface PlanCard { tier: '精讲' | '略讲' | '不讲'; arranged: boolean; items: Record<string, PlanItem> }
export interface LessonPlan { view: 'chapter' | 'paper'; orders: Record<'chapter' | 'paper', Record<string, string[]>>; cards: Record<string, PlanCard> }

function itemErrorCards(item: LessonItem): LessonErrorCard[] {
  return [...item.parts.flatMap(p => p.steps.flatMap(s => s.errors)), ...item.errors_unplaced]
}

export function extractPlan(deck: LessonDeck): LessonPlan {
  const orders = { chapter: {} as Record<string, string[]>, paper: {} as Record<string, string[]> }
  for (const view of ['chapter', 'paper'] as const) {
    for (const b of deck.views[view] ?? []) orders[view][String(b.id)] = [...b.cards]
  }
  const cards: Record<string, PlanCard> = {}
  for (const [cid, card] of Object.entries(deck.cards)) {
    const items: Record<string, PlanItem> = {}
    for (const item of card.items) {
      const errors: Record<string, PlanError> = {}
      const added: PlanAdded[] = []
      for (const ec of itemErrorCards(item)) {
        if (ec.added && ec.step) {
          added.push({ id: ec.id, step: ec.step, key: ec.samples[0]?.key ?? '', included: !!ec.included, focus: ec.focus ? [...ec.focus] : null, title: ec.title })
          continue
        }
        errors[ec.id] = {
          included: !!ec.included,
          sample: ec.samples[0]?.key ?? null,
          focus: ec.focus ? [...ec.focus] : null,
          title: String(ec.title), transcript_html: String(ec.transcript_html),
          details: ec.details.map(String), fix_html: String(ec.fix_html),
        }
      }
      const steps: Record<string, PlanStep> = {}
      for (const s of item.parts.flatMap(p => p.steps)) {
        steps[s.id] = { prompt_html: s.prompt_html, hint_html: s.hint_html, task_html: s.task_html, results_html: [...s.results_html] }
      }
      items[item.id] = {
        parts: Object.fromEntries(item.parts.map(p => [p.key, !!p.included])),
        steps, errors, added,
      }
    }
    cards[cid] = { tier: card.tier, arranged: !!card.arranged, items }
  }
  return { view: deck.view === 'paper' ? 'paper' : 'chapter', orders, cards }
}

/* ---------- api ---------- */

function decodeState(value: unknown): LessonState {
  if (!isRecord(value) || typeof value.source_changed !== 'boolean') throw new Error('Invalid lesson state')
  const draft = value.draft
  if (draft !== null && (!isRecord(draft) || !Number.isSafeInteger(draft.revision)
    || typeof draft.source_id !== 'string' || !isRecord(draft.plan) || !isRecord(draft.plan.cards))) {
    throw new Error('Invalid lesson draft')
  }
  return value as unknown as LessonState
}
function decodeRefresh(value: unknown): LessonRefresh {
  if (!isRecord(value) || typeof value.source_id !== 'string') throw new Error('Invalid refresh')
  return value as unknown as LessonRefresh
}
function decodeContent(value: unknown): LessonCardContent {
  if (!isRecord(value) || !Array.isArray(value.figures_q) || !Array.isArray(value.figures_a)) throw new Error('Invalid card content')
  if (value.assets !== undefined && (!isRecord(value.assets)
    || !Object.values(value.assets).every(v => typeof v === 'string'))) throw new Error('Invalid card content')
  return value as unknown as LessonCardContent
}
function root(sid: number, cls: string, suffix = '') {
  return `/api/sessions/${sid}/review-lesson${suffix}?class_name=${encodeURIComponent(cls)}`
}
export const reviewLessonsApi = {
  get(sid: number, cls: string, signal?: AbortSignal) {
    return apiClient.request(root(sid, cls), { decode: decodeState, signal })
  },
  create(sid: number, cls: string) {
    return apiClient.request(root(sid, cls), { method: 'POST', decode: decodeState, timeoutMs: 120000 })
  },
  save(sid: number, cls: string, revision: number, plan: LessonPlan) {
    return apiClient.request(root(sid, cls), { method: 'PUT', body: { revision, plan }, decode: decodeState })
  },
  refreshPreview(sid: number, cls: string, revision: number) {
    return apiClient.request(root(sid, cls, '/refresh'), { method: 'POST', body: { revision }, timeoutMs: 120000, decode: decodeRefresh })
  },
  refreshApply(sid: number, cls: string, revision: number, sourceId: string) {
    return apiClient.request(root(sid, cls, '/refresh'), { method: 'POST', body: { revision, source_id: sourceId }, decode: decodeState })
  },
  restore(sid: number, cls: string, revision: number) {
    return apiClient.request(root(sid, cls, '/restore-before-refresh'), { method: 'POST', body: { revision }, decode: decodeState })
  },
  cardContent(sid: number, cls: string, cardId: string) {
    return apiClient.request(root(sid, cls, `/cards/${encodeURIComponent(cardId)}/content`), { readOnly: true, decode: decodeContent })
  },
  export(sid: number, cls: string, revision: number) {
    return apiClient.request(root(sid, cls, '/exports'), { method: 'POST', body: { revision }, decode: decodeJobResponse })
  },
  htmlUrl(sid: number, cls: string, jobId: number) { return root(sid, cls, `/exports/${jobId}/html`) },
  assetUrl(sid: number, name: string) { return root(sid, '', `/assets/${encodeURIComponent(name)}`).split('?')[0] },
}
