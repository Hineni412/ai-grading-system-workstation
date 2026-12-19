import type { AssemblyQuestion, PaperPrintLayout, QuestionPrintSettings } from '../../api/assembly'
import { decodeAssemblyDraft } from '../../api/assembly'
import { apiClient } from '../../api/client'
import { canonicalTypeGroup } from './assembly-sheet'

export const formats = {
  A4: 'A4 单栏', A4x2: 'A4 横向双栏', A3: 'A3 双栏', B4: 'B4 单栏',
  B4x2: 'B4 横向双栏', '8K': '8 开双栏', '16K': '16 开单栏', B5: 'B5 单栏',
}
export const fontLabels = ['主标题', '副标题与信息', '大题标题', '题干', '选项', '答案解析']
export const lineCounts = [0, 2, 4, 6, 8, 12, 16, 24]
export const papers = { student: '学生版', teacher: '教师版' }
export const editions = { ...papers, sheet: '答题卡' }
export type Edition = keyof typeof editions
export const paperBundles = { ...papers, pair: '学生卷 + 教师卷' }
export const bundles = { ...editions, exam: '学生卷 + 答题卡', pair: paperBundles.pair, all: '三份全部导出' }
export type Bundle = keyof typeof bundles
export const exportFormats = { docx: 'Word', pdf: 'PDF' }
export type PrintFormat = keyof typeof exportFormats

export function sizes(base: number) {
  return [22, 15, 16, 15, 15, 14].map(v => Math.round(v * base / 15 * 2) / 2)
}

export function defaults(): PaperPrintLayout {
  return { paper: 'A4', answer_sheet: false, seal: false, base: 15, fonts: sizes(15), duration: null,
    fields: '班级  姓名  考号', notes: '', knowledge: false, items: {} }
}

export function item(layout: PaperPrintLayout, q: AssemblyQuestion): QuestionPrintSettings {
  const settings = layout.items[q.id]
  return {
    position: settings?.position ?? 'auto', scale: settings?.scale ?? 100,
    option_scale: settings?.option_scale ?? 100, option_columns: settings?.option_columns ?? 0,
    score: settings?.score ?? q.score_value,
    lines: settings?.lines ?? (canonicalTypeGroup(q.question_type) === '解答题' ? 8 : 0),
    checked_revision: settings?.checked_revision ?? '',
  }
}

export function outlineText(text: string) {
  // Preserve delimiters and line breaks inside equations for QuestionHtmlBlock.
  return text.replace(/\[\[IMAGE:[^\]]+\]\]/gi, '〔图〕').replace(/<\/?(?:p|br|span|div|table|tr|th|td|b|i|sup|sub)\b[^>]*>/gi, ' ')
    .trim().replace(/^[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]\s*/, '')
}

export interface PrintRegion {
  id: number
  x: number
  y: number
  width: number
  height: number
}
export interface PrintFigure extends PrintRegion {
  kind: 'options' | 'figure'
  scale: number
  max_scale: number
  width_mm: number
}
export interface PrintPage {
  image: string
  width: number
  regions: PrintRegion[]
  figures: PrintFigure[]
}
interface Preview {
  total: number
  pages: PrintPage[]
}
interface Copy {
  id: string
  title: string
  count: number
  revision: string
}
const api = '/api/question-assembly/'
const copies = api + 'paper-copies'
const decodeCopies = (data: unknown) => {
  if (!Array.isArray(data) || data.some(d => !/^[a-f0-9]{32}$/.test(d.id))) throw new Error('试卷列表不可用')
  return data as Copy[]
}
export const printApi = {
  copies: () => apiClient.request(copies, { decode: decodeCopies, cache: 'no-store' }),
  archive: (revision: string) => apiClient.request(copies + '?revision=' + encodeURIComponent(revision),
    { method: 'POST', decode: decodeCopies }),
  open: (id: string) => apiClient.request(copies + '/' + id, { decode: decodeAssemblyDraft, cache: 'no-store' }),
  remove: (id: string) => apiClient.request(copies + '/' + id, { method: 'DELETE', decode: decodeCopies }),
  preview(revision: string, edition: Edition, offset: number, signal: AbortSignal) {
    const query = new URLSearchParams({ revision, edition, offset: String(offset), format: 'pdf' })
    return apiClient.request(api + 'print/preview?' + query, {
      signal, cache: 'no-store', timeoutMs: 180000,
      decode(data) {
        const value = data as Preview
        if (!Array.isArray(value?.pages) || value.pages.some(p => !p.image.startsWith('data:image/png;base64,') ||
          !Array.isArray(p.regions))) throw new Error('预览不可用')
        return value
      },
    })
  },
  async download(revision: string, edition: Bundle, title: string, format: PrintFormat = 'docx') {
    const query = new URLSearchParams({ revision, edition, format })
    const { blob } = await apiClient.download(api + 'print/download?' + query, { timeoutMs: 240000 })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = (title || '数学试卷').replace(/[\\/:*?"<>|]/g, '_') + '-' + bundles[edition] +
      (edition in editions ? '.' + format : '.zip')
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 30000)
  },
}
