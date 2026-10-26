import { apiClient } from './client'
import { decodeJobResponse } from './jobs'
import { isRecord } from './validation'
import type { EntranceProfileReport } from './question-bank'

export interface TrendCitation {
  question_id: number; part_id: string; quote: string; explanation: string
}
export type TrendKind = 'stable' | 'changed' | 'uncertain'
export interface TrendInsight {
  title: string; kind: TrendKind; summary: string; boundary: string; evidence: TrendCitation[]
}
export interface TrendExample { year: number; task: string; citation: TrendCitation }
export interface TrendComparison {
  title: string; kind: TrendKind; observation: string; examples: TrendExample[]
}
export interface TrendTeaching {
  volume_id: string; chapter_id: string; relation: 'direct' | 'prerequisite' | 'review'
  focus: string; action: string; boundary: string; evidence: TrendCitation[]
}
export interface TrendOccurrence {
  paper_id: number; question_id: number; number: string; position: string; form: string
  points: number | null; difficulty: number | null
}
export interface TrendVolume {
  id: string; label: string; order: number; chapters: { id: string; title: string }[]
}
export interface TrendStatistics {
  papers: EntranceProfileReport['reference']['used']
  structure: EntranceProfileReport['structure']
  occurrences: TrendOccurrence[]
  difficulty: { paper_id: number; year: number; average_difficulty: number | null; difficulty_count: number; question_count: number }[]
  gaps: Record<string, number>
  curriculum: TrendVolume[]
}
export interface EntranceTrendReport {
  id: string; created_at: string; model: string; input_scope: string
  statistics: TrendStatistics
  analysis: {
    headline: string; summary: string; insights: TrendInsight[]; comparisons: TrendComparison[]
    teaching: TrendTeaching[]; limitations: string[]
  }
}
export interface TrendWorkspace {
  report: EntranceTrendReport | null; stale: boolean
  job_id: number | null; job_status: string | null; job_error: string | null
}
export interface TrendPreview {
  request_id: string; model: string; question_count: number; years: number[]
  input_chars: number; request_limit: number; output_token_limit: number
  missing_evidence: number; missing_knowledge: number; image_scope: string; cost_note: string
}
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const text = (v: unknown): v is string => typeof v === 'string'
function citation(v: unknown): v is TrendCitation {
  return isRecord(v) && Number.isSafeInteger(v.question_id) && Number(v.question_id) > 0
    && text(v.part_id) && text(v.quote) && text(v.explanation)
}
function kind(v: unknown): v is TrendKind { return v === 'stable' || v === 'changed' || v === 'uncertain' }
function decodeWorkspace(v: unknown): TrendWorkspace {
  if (!isRecord(v) || typeof v.stale !== 'boolean'
    || (v.job_id !== null && !Number.isSafeInteger(v.job_id))
    || (v.job_status !== null && !text(v.job_status)) || (v.job_error !== null && !text(v.job_error))) {
    throw new Error('趋势报告状态格式不完整')
  }
  if (v.report !== null) {
    const r = v.report
    if (!isRecord(r) || !text(r.id) || !text(r.created_at) || !text(r.model) || !text(r.input_scope)
      || !isRecord(r.statistics) || !isRecord(r.analysis)) throw new Error('趋势报告格式不完整')
    const s = r.statistics, a = r.analysis
    if (!Array.isArray(s.papers) || !s.papers.every(p => isRecord(p) && finite(p.id) && finite(p.year) && text(p.title))
      || !isRecord(s.structure) || !isRecord(s.gaps)
      || !Array.isArray(s.occurrences) || !s.occurrences.every(o => isRecord(o)
        && finite(o.paper_id) && finite(o.question_id) && text(o.number) && text(o.form)
        && (o.difficulty === null || (finite(o.difficulty) && o.difficulty >= 1 && o.difficulty <= 10)))
      || !Array.isArray(s.curriculum) || !s.curriculum.every(c => isRecord(c) && text(c.id) && text(c.label)
        && Array.isArray(c.chapters) && c.chapters.every(ch => isRecord(ch) && text(ch.id) && text(ch.title)))
      || !text(a.headline) || !text(a.summary)
      || !Array.isArray(a.insights) || !a.insights.every(i => isRecord(i) && text(i.title) && kind(i.kind)
        && text(i.summary) && text(i.boundary) && Array.isArray(i.evidence) && i.evidence.every(citation))
      || !Array.isArray(a.comparisons) || !a.comparisons.every(c => isRecord(c) && text(c.title) && kind(c.kind)
        && text(c.observation) && Array.isArray(c.examples) && c.examples.every(e => isRecord(e)
          && finite(e.year) && text(e.task) && citation(e.citation)))
      || !Array.isArray(a.teaching) || !a.teaching.every(t => isRecord(t) && text(t.volume_id)
        && text(t.chapter_id) && text(t.focus) && text(t.action) && text(t.boundary)
        && ['direct', 'prerequisite', 'review'].includes(String(t.relation))
        && Array.isArray(t.evidence) && t.evidence.every(citation))
      || !Array.isArray(a.limitations) || !a.limitations.every(text)) throw new Error('趋势报告的证据或统计格式不完整')
  }
  return v as unknown as TrendWorkspace
}
function decodePreview(v: unknown): TrendPreview {
  if (!isRecord(v) || !text(v.request_id) || !/^[a-f0-9]{32}$/.test(v.request_id)
    || !text(v.model) || !finite(v.question_count) || !finite(v.input_chars)
    || !finite(v.missing_evidence) || !finite(v.missing_knowledge)
    || v.request_limit !== 1 || !finite(v.output_token_limit)
    || !Array.isArray(v.years) || !v.years.every(finite)
    || !text(v.image_scope) || !text(v.cost_note)) throw new Error('分析确认范围格式不完整')
  return v as unknown as TrendPreview
}
export const entranceTrendsApi = {
  get(signal?: AbortSignal) {
    return apiClient.request('/api/question-bank/entrance-trends', { decode: decodeWorkspace, signal })
  },
  prepare() {
    return apiClient.request('/api/question-bank/entrance-trends/prepare', {
      method: 'POST', body: {}, decode: decodePreview, timeoutMs: 120000,
    })
  },
  submit(requestId: string) {
    return apiClient.request('/api/question-bank/entrance-trends/jobs', {
      method: 'POST', body: { request_id: requestId, confirmed: true }, decode: decodeJobResponse,
    })
  },
}
