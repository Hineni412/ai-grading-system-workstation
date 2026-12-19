import { apiClient } from './client'
import { isRecord, isStringArray, isPositiveInteger, isNonnegativeInteger, requireSessionId, isRevision } from './validation'

export type Lens = 'skill' | 'kind'
export const cohorts = {
  all: '本场失分', repeat: '本场跨题', again: '跨场再错', both: '两者都有', better: '本场改善',
  absent: '本场未观测', pending: '待核对', history: '各场合计', completed: '本场完成', observed: '本场观测',
}
export type Cohort = keyof typeof cohorts
export type Context = { session: number; className: string; limit: number }
export type Selection = Context & { revision: string; axis: Lens; key: string }
export interface Exam { id: number; name: string; volume: string; order: number; date: string }
export interface CauseRow {
  key: string; name: string; volume: number; subtitle: string; terms: string[]; comparable: number
  cells: Record<string, number>; counts: Record<Cohort, number>
}
export interface Overview {
  current_revision: string
  revision: string; classes: string[]; exams: Exam[]; total: number; skipped: number; known: number
  missing: number; methods: number; coverage: Record<string, number>[]; warnings: string[]; skill: CauseRow[]; kind: CauseRow[]
}
export interface Member { id: number; name: string; group: string }
export interface Attempt {
  cause_key?: string; cause_name?: string; performance_name?: string; repeated?: boolean; action_confirmed?: boolean
  comparison?: [number, number | null, number, number | null]
  uid: number; exam: number; q: string; skill: string; name: string; kind: string; state: string
  step: string; origins: string[]; basis: string; source: string; goal: string; refs: string[]
  ink: string; note: string; pattern: string; title: string; image: string; case_id?: string; label?: string
  version: string; points: string[]
}
export interface Base { key: string; name: string; path: string[]; volume: number; ids: number[]; observed: number }
export interface Missing { uid: number; q: string; reason: string; image: string; member?: Member; ink?: string; note?: string; goal?: string }
export interface Detail {
  reasons: Record<number, string>
  revision: string; events: Attempt[]; bases: Base[]; groups: Record<Cohort, number[]>; members: Member[]; missing: Missing[]
}
export interface Older { ids: number[]; exams: number; warnings: string[]; books: Record<string, number[]> }
export interface Slot extends Exam { events: Attempt[]; status: string; older: boolean }
interface Foundation { key: string; name: string; volume: number }
interface Pattern extends Foundation {
  pattern: string; kind: string; errors: number; observed: number; exams: number
  mechanisms?: { kind: string; errors: number }[]
}
export interface History {
  slots: Slot[]; warnings: string[]; related: Record<string, string>; content_volume: number
  patterns?: Pattern[]; candidates?: Foundation[]
}

function list(v: unknown, check: (x: unknown) => boolean) {
  return Array.isArray(v) && v.every(check)
}
function strings(v: Record<string, unknown>, keys: string) {
  return keys.split(' ').every(k => typeof v[k] === 'string')
}
const counts = (v: unknown) => isRecord(v) && Object.values(v).every(isNonnegativeInteger)
const ids = (v: unknown) => list(v, isPositiveInteger)
const exam = (v: unknown) => isRecord(v) && isPositiveInteger(v.id) && strings(v, 'name date volume') && isNonnegativeInteger(v.order)
function row(v: unknown) {
  if (!isRecord(v) || !isRecord(v.counts)) return false
  const n = v.counts
  return strings(v, 'key name subtitle') && isNonnegativeInteger(v.volume) && isStringArray(v.terms)
    && counts(v.cells) && isNonnegativeInteger(v.comparable) && Object.keys(cohorts).every(k => isNonnegativeInteger(n[k]))
}
function attempt(v: unknown) {
  return isRecord(v) && isPositiveInteger(v.uid) && isPositiveInteger(v.exam)
    && strings(v, 'q skill name kind state step basis source goal ink note pattern title image version')
    && isStringArray(v.origins) && isStringArray(v.points) && isStringArray(v.refs)
    && ['cause_key', 'cause_name', 'performance_name'].every(k => v[k] === undefined || typeof v[k] === 'string')
    && (v.repeated === undefined || typeof v.repeated === 'boolean')
    && (v.action_confirmed === undefined || typeof v.action_confirmed === 'boolean')
    && (v.comparison === undefined || (Array.isArray(v.comparison) && v.comparison.length === 4
      && v.comparison.every((n, i) => isNonnegativeInteger(n) || (i % 2 === 1 && n === null))))
    && (v.case_id === undefined || strings(v, 'case_id label'))
}
function decodeOverview(v: unknown) {
  if (!isRecord(v) || !isRevision(v.revision) || !isRevision(v.current_revision) || !isStringArray(v.classes) || !isStringArray(v.warnings)
      || !list(v.exams, exam) || !Array.isArray(v.exams) || !v.exams.length || !list(v.coverage, counts)
      || !Array.isArray(v.coverage) || v.coverage.length !== v.exams.length
      || ![v.total, v.known, v.missing, v.methods, v.skipped].every(isNonnegativeInteger)
      || !list(v.skill, row) || !list(v.kind, row)) throw Error('错因统计格式不完整')
  return v as unknown as Overview
}
function decodeDetail(v: unknown) {
  if (!isRecord(v) || !isRecord(v.groups) || !isRevision(v.revision) || !ids(v.groups.all)
      || !Object.values(v.groups).every(ids) || !list(v.events, attempt)
      || !list(v.members, m => isRecord(m) && isPositiveInteger(m.id) && strings(m, 'name group'))
      || !isRecord(v.reasons) || !isStringArray(Object.values(v.reasons))
      || !list(v.missing, m => isRecord(m) && isPositiveInteger(m.uid) && strings(m, 'reason q image')
        && (m.ink === undefined || strings(m, 'ink note goal')))
      || !list(v.bases, b => isRecord(b) && strings(b, 'name key') && isStringArray(b.path) && ids(b.ids)
        && isNonnegativeInteger(b.volume) && isNonnegativeInteger(b.observed))) throw Error('学生记录格式不完整')
  return v as unknown as Detail
}
function read<T>(ctx: Context, path: string, args: Record<string, string>, decode: (v: unknown) => T, signal: AbortSignal) {
  const params = new URLSearchParams({ class_name: ctx.className, limit: String(ctx.limit), ...args })
  return apiClient.request(`/api/sessions/${requireSessionId(ctx.session)}/class-analysis/cause-analysis${path}?${params}`, { decode, signal })
}
const selected = ({ key, axis, revision }: Selection) => ({ key, axis, revision })
export const causeApi = {
  overview: (ctx: Context, signal: AbortSignal) => read(ctx, '', {}, decodeOverview, signal),
  detail: (ctx: Selection, signal: AbortSignal) => read(ctx, '/detail', selected(ctx), decodeDetail, signal),
  missing: (ctx: Context, revision: string, signal: AbortSignal, axis: 'missing' | 'methods' = 'missing') =>
    read(ctx, '/detail', { key: '', axis, revision }, decodeDetail, signal),
  bases: (ctx: Selection, base: string, signal: AbortSignal) =>
    read(ctx, '/prerequisites', { key: ctx.key, revision: ctx.revision, base }, v => {
      if (!isRecord(v) || v.revision !== ctx.revision || !isNonnegativeInteger(v.exams) || !ids(v.ids)
        || !isRecord(v.books) || !Object.values(v.books).every(ids)
        || !isStringArray(v.warnings)) throw Error('基础卡点记录不完整')
      return v as unknown as Older
    }, signal),
  history: (ctx: Selection, uid: number, base: string, older: boolean, related: string, signal: AbortSignal) =>
    read(ctx, '/history', { ...selected(ctx), base, related, student_id: String(uid), older: String(older) }, v => {
      if (!isRecord(v) || v.revision !== ctx.revision || !isStringArray(v.warnings)
        || !isNonnegativeInteger(v.content_volume) || !isRecord(v.related) || !isStringArray(Object.values(v.related))
        || (v.patterns !== undefined && !list(v.patterns, p => isRecord(p) && strings(p, 'key name pattern kind')
          && (p.mechanisms === undefined || list(p.mechanisms, m => isRecord(m) && strings(m, 'kind') && isPositiveInteger(m.errors)))
          && isNonnegativeInteger(p.volume) && isPositiveInteger(p.errors) && isPositiveInteger(p.observed)
          && isPositiveInteger(p.exams) && p.errors <= p.observed && p.exams <= p.errors))
        || (v.candidates !== undefined && !list(v.candidates, p => isRecord(p)
          && strings(p, 'key name') && isNonnegativeInteger(p.volume)))
        || !list(v.slots, s => exam(s) && isRecord(s) && typeof s.status === 'string' && typeof s.older === 'boolean'
          && list(s.events, e => attempt(e) && isRecord(e) && e.uid === uid && e.exam === s.id))) throw Error('作答历史不完整')
      return v as unknown as History
    }, signal),
}
