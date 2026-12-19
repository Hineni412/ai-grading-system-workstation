import { apiClient } from './client'
import { decodeJobResponse } from './jobs'
import { isRecord } from './validation'

export interface LessonSample { key: string; label: string; crop: string | null; score: number; max: number; band?: string }
export const LESSON_VIEWS = ['themes', 'paper', 'chapter'] as const
export type LessonView = typeof LESSON_VIEWS[number]
export const THEME_ORDER = 'theme-order'
export interface LessonSettings { opening: boolean; theme_names: boolean; recap: boolean; praise_names: boolean }
export type ExportMode = 'classroom' | 'share'
export type StagePage = 'diagnosis' | 'chart' | 'steps' | 'paper'
export type Plugin = 'chart' | 'diagnosis' | 'paper' | 'steps' | 'clue' | 'reference' | 'variants'
export interface Teaching {
  included: boolean
  plugins: Record<Plugin, boolean>
  sampleIds: string[]
  variantIds: number[]
  countdown: number
  displayMode: 'single' | 'compare'
}
export interface SampleCandidate {
  id: string; name: string; cls: string; label: string; tag: string; hopeful: boolean; score: number; max: number
}
export interface SampleView { src: string | null; workBox: number[] | null }
export interface VariantContent { id: number; stem: string; answer: string; match: string }
export interface Materials { variants: VariantContent[]; images: Record<string, string> }
export interface Studio {
  focus: boolean; cause: string; segment: string; chart: boolean; steps: boolean
  clue: boolean; reference: boolean; samples: SampleCandidate[]
}
export interface LessonVariant { id: number; difficulty?: number | null; label: string; match: string; preview?: string }
export interface LessonSampleOption { key: string; label: string; score: number; max: number; alternative: boolean }
export interface LessonSampleSelection { wrong: string[]; comparison: string | null }
export interface LessonTopic { key: string; kind: 'cause' | 'step'; title: string }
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
export interface LessonDistGroup { answer: string; answer_html: string; count: number; blank: boolean; note: { category: string | null; pattern: string | null; explanation: string | null } | null }
export interface LessonItem {
  id: string; label: string; kind: string; max: number; rate: number | null
  attempts: number; lost: number; bank_id: number | null
  stem_html: string; type_key: string; type_display: string; notice: string
  answer_html: string; parts: LessonPart[]; errors_unplaced: LessonErrorCard[]
  distribution: { correct: number | null; total: number; answer_html: string; groups: LessonDistGroup[] } | null
  blank_line: { blank: number; review: number }
  crop_pool: LessonSample[]
  topics?: LessonTopic[]
  lesson_samples?: Record<'wrong' | 'comparison', LessonSampleOption[]>
  sample_selection: LessonSampleSelection
  teaching: Teaching
  studio?: Studio
}
export interface LessonCard {
  id: string; label: string; number: number; items: LessonItem[]
  arranged: boolean; tier: '精讲' | '略讲' | '不讲'; tier_estimated: boolean
  rate: number | null; of: number; not_full: number
  stems: string[]; answer_html: string; summary_html: string; bank_id: number | null
  type_key: string; type_display: string; key_steps: string[]
  key_names: Record<string, string>; kind: string; links: string[]
  figures_q: { role: string; src: string }[]; figures_a: { role: string; src: string }[]
  stem_html?: string; assets?: Record<string, string>; has_solution?: boolean; solution_html?: string
  variant_candidates?: LessonVariant[]
  variant_ids: number[]
}
export interface LessonBlock { id: string; volume: string; title: string; cards: string[]; rate: number | null; kind: string }
export interface LessonDeck {
  view: LessonView
  views: Record<LessonView, LessonBlock[]>
  cards: Record<string, LessonCard>; card_order: string[]
  theme_order: string[]
  settings: LessonSettings
  data_level: { step_records?: boolean; transcripts?: boolean; causes?: boolean; options?: boolean; scans?: boolean; notices: string[] }
  assets?: Record<string, string>
}
export interface ClassroomDeck {
  view: LessonView
  revision: number
  title: string
  class_name: string
  blocks: Pick<LessonBlock, 'id' | 'title' | 'cards' | 'kind'>[]
  cards: Record<string, unknown>
  assets: Record<string, string>
  opening: unknown
  theme_diagnosis: unknown
  recap: unknown
}
export interface LessonDraft {
  session_id: number; class_name: string; class_names: string[]; title: string
  student_count: number; revision: number; saved_at: string; source_id: string
  format: string; source_version: unknown; plan: LessonPlan
}
export interface LessonState {
  draft: LessonDraft | null; deck: LessonDeck | null
  source_changed: boolean; legacy_draft: boolean; sample_review: string[]
}
export interface LessonCardContent extends Pick<LessonCard, 'figures_q' | 'figures_a' | 'assets'> {
  stem_html: string
}

/* ---------- plan ---------- */

export interface PlanStep { prompt_html: string; hint_html: string; task_html: string; results_html: string[] }
export interface PlanError { included: boolean; sample: string | null; focus: number[] | null; title: string; transcript_html: string; details: string[]; fix_html: string }
export interface PlanAdded { id: string; step: string; key: string; included: boolean; focus: number[] | null; title: string }
export interface PlanItem { teaching?: Teaching; parts: Record<string, boolean>; steps: Record<string, PlanStep>; errors: Record<string, PlanError>; added: PlanAdded[]; samples: LessonSampleSelection }
export interface PlanCard { tier: '精讲' | '略讲' | '不讲'; arranged: boolean; items: Record<string, PlanItem>; variants: number[] }
export interface LessonPlan { view: LessonView; orders: Record<LessonView, Record<string, string[]>>; cards: Record<string, PlanCard>; settings: LessonSettings }

function itemErrorCards(item: LessonItem): LessonErrorCard[] {
  return [...item.parts.flatMap(p => p.steps.flatMap(s => s.errors)), ...item.errors_unplaced]
}

export function extractPlan(deck: LessonDeck): LessonPlan {
  const orders: LessonPlan['orders'] = { chapter: {}, paper: {}, themes: { [THEME_ORDER]: [...deck.theme_order] } }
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
        teaching: item.teaching && { ...item.teaching, plugins: { ...item.teaching.plugins },
          sampleIds: [...item.teaching.sampleIds], variantIds: [...item.teaching.variantIds] },
        parts: Object.fromEntries(item.parts.map(p => [p.key, !!p.included])),
        steps, errors, added, samples: { wrong: [...item.sample_selection.wrong], comparison: item.sample_selection.comparison },
      }
    }
    cards[cid] = { tier: card.tier, arranged: !!card.arranged, items, variants: [...card.variant_ids] }
  }
  return { view: deck.view, orders, cards, settings: { ...deck.settings } }
}

/* ---------- api ---------- */

function decodeState(value: unknown): LessonState {
  if (!isRecord(value) || typeof value.source_changed !== 'boolean' || !Array.isArray(value.sample_review)
    || !value.sample_review.every(label => typeof label === 'string')) throw new Error('Invalid lesson state')
  const draft = value.draft
  if (draft !== null && (!isRecord(draft) || !Number.isSafeInteger(draft.revision)
    || typeof draft.source_id !== 'string' || !isRecord(draft.plan) || !isRecord(draft.plan.cards))) {
    throw new Error('Invalid lesson draft')
  }
  return value as unknown as LessonState
}
function decodeExport(value: unknown) {
  const job = decodeJobResponse(value)
  const lesson = isRecord(value) && value.lesson != null ? decodeState(value.lesson) : null
  return { job, lesson }
}
function decodeContent(value: unknown): LessonCardContent {
  if (!isRecord(value) || typeof value.stem_html !== 'string'
    || !Array.isArray(value.figures_q) || !Array.isArray(value.figures_a)) throw new Error('Invalid card content')
  if (value.assets !== undefined && (!isRecord(value.assets)
    || !Object.values(value.assets).every(v => typeof v === 'string'))) throw new Error('Invalid card content')
  return value as unknown as LessonCardContent
}
function decodeClassroom(value: unknown): ClassroomDeck {
  if (!isRecord(value) || !Array.isArray(value.blocks) || !isRecord(value.cards)
    || !isRecord(value.assets) || !Number.isSafeInteger(value.revision)) throw new Error('课堂预览数据无法读取。')
  return value as unknown as ClassroomDeck
}
function decodeBasketIds(value: unknown): number[] {
  if (!isRecord(value) || !Array.isArray(value.ids)
    || !value.ids.every(id => typeof id === 'number' && Number.isSafeInteger(id) && id > 0)) {
    throw new Error('变式题清单无法读取。')
  }
  return value.ids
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
  syncScores(sid: number, cls: string, revision: number, signal?: AbortSignal) {
    return apiClient.request(root(sid, cls, '/refresh'), {
      method: 'POST', body: { revision, sync_scores: true }, timeoutMs: 120000, decode: decodeState, signal,
    })
  },
  cardContent(sid: number, cls: string, cardId: string, sourceId?: string) {
    const path = root(sid, cls, `/cards/${encodeURIComponent(cardId)}/content`)
    const query = sourceId === undefined ? '' : `&source_id=${encodeURIComponent(sourceId)}`
    return apiClient.request(path + query, { readOnly: true, decode: decodeContent })
  },
  classroom(sid: number, cls: string, revision: number, cardId?: string, signal?: AbortSignal) {
    const params = new URLSearchParams({ revision: String(revision) })
    if (cardId !== undefined) params.set('card_id', cardId)
    return apiClient.request(root(sid, cls, '/classroom') + '&' + params, {
      decode: decodeClassroom, signal, timeoutMs: 120000,
    })
  },
  handoutUrl(sid: number, cls: string, revision: number, download = false) {
    return root(sid, cls, '/handout') + '&' + new URLSearchParams({ revision: String(revision), download: String(download) })
  },
  basketIds(sid: number, cls: string, revision: number) {
    return apiClient.request(root(sid, cls, '/basket-variants') + '&revision=' + revision, { decode: decodeBasketIds })
  },
  stage(draft: LessonDraft, plan: LessonPlan, question: string | null, page: StagePage, signal: AbortSignal) {
    const url = root(draft.session_id, draft.class_name, '/stage') + '&source_id=' + encodeURIComponent(draft.source_id)
    return apiClient.request(url, {
      method: 'POST', body: { revision: draft.revision, plan, question, page }, signal, timeoutMs: 120000,
      decode: value => {
        if (!isRecord(value) || typeof value.html !== 'string') throw new Error('课件预览内容异常')
        return value.html
      },
    })
  },
  materials(draft: LessonDraft, question: string, signal: AbortSignal) {
    const url = root(draft.session_id, draft.class_name, '/materials')
    return apiClient.request(url + '&' + new URLSearchParams({ source_id: draft.source_id, question }), {
      signal, decode: value => {
        if (!isRecord(value) || !Array.isArray(value.variants) || !isRecord(value.images)) throw new Error('题库内容异常')
        return value as unknown as Materials
      },
    })
  },
  sample(draft: LessonDraft, question: string, key: string, signal: AbortSignal) {
    const url = root(draft.session_id, draft.class_name, '/sample')
    return apiClient.request(url + '&' + new URLSearchParams({ source_id: draft.source_id, question, key }), {
      signal, decode: value => {
        if (!isRecord(value) || (value.src !== null && typeof value.src !== 'string')) throw new Error('原卷内容异常')
        return value as unknown as SampleView
      },
    })
  },
  export(sid: number, cls: string, revision: number, exportMode: ExportMode) {
    return apiClient.request(root(sid, cls, '/exports'), {
      method: 'POST', body: { revision, exportMode }, timeoutMs: 120000, decode: decodeExport,
    })
  },
  htmlUrl(sid: number, cls: string, jobId: number) { return root(sid, cls, `/exports/${jobId}/html`) },
  assetUrl(sid: number, name: string) { return root(sid, '', `/assets/${encodeURIComponent(name)}`).split('?')[0] },
}
